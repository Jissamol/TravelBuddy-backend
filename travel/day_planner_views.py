from django.db import transaction
from django.db.models import Max
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from djangorestframework_camel_case.parser import CamelCaseJSONParser

from .models import PlanItinerary, TravelPlan, TripDay
from .serializers import (
    DayPlanReorderSerializer,
    MoveDayActivitySerializer,
    PlanItinerarySerializer,
    TravelPlanSerializer,
    TripDaySerializer,
)
from .views import get_trip_with_access


def is_trip_editor(user, plan):
    """Return True when the authenticated user owns or collaborates on the trip."""
    if not user or not user.is_authenticated:
        return False
    return plan.user == user or plan.collaborators.filter(id=user.id).exists()


def _resequence_day(plan, day_number):
    """Normalize order_in_day values sequentially for a given trip day."""
    items = list(
        PlanItinerary.objects.filter(travel_plan=plan, day_number=day_number)
        .order_by("order_in_day", "id")
    )
    to_update = []
    for idx, item in enumerate(items):
        if item.order_in_day != idx:
            item.order_in_day = idx
            to_update.append(item)
    if to_update:
        PlanItinerary.objects.bulk_update(to_update, ["order_in_day"])


def _ensure_trip_days(plan):
    """Ensure TripDay rows exist for 1..total_days and link any unlinked stops."""
    max_item_day = (
        PlanItinerary.objects.filter(travel_plan=plan)
        .aggregate(max_day=Max("day_number"))
        .get("max_day")
        or 1
    )
    max_existing_day = (
        TripDay.objects.filter(travel_plan=plan)
        .aggregate(max_day=Max("day_number"))
        .get("max_day")
        or 0
    )
    total_days = max(plan.total_days or 1, max_item_day, max_existing_day)

    existing_days = {
        d.day_number: d for d in TripDay.objects.filter(travel_plan=plan)
    }
    missing = [
        TripDay(travel_plan=plan, day_number=day_num)
        for day_num in range(1, total_days + 1)
        if day_num not in existing_days
    ]
    if missing:
        TripDay.objects.bulk_create(missing, ignore_conflicts=True)
        existing_days = {
            d.day_number: d for d in TripDay.objects.filter(travel_plan=plan)
        }

    # Link any unlinked or mismatched PlanItinerary rows to their TripDay
    unlinked = []
    for item in PlanItinerary.objects.filter(travel_plan=plan):
        target_day_num = max(1, item.day_number or 1)
        target_trip_day = existing_days.get(target_day_num)
        if target_trip_day and (
            item.trip_day_id != target_trip_day.id or item.day_number != target_day_num
        ):
            item.day_number = target_day_num
            item.trip_day = target_trip_day
            unlinked.append(item)
    if unlinked:
        PlanItinerary.objects.bulk_update(unlinked, ["day_number", "trip_day"])

    if (plan.total_days or 1) != total_days:
        plan.total_days = total_days
        plan.save(update_fields=["total_days", "updated_at"])

    return total_days, existing_days


def _build_day_planner_payload(request, plan):
    """Serialize trip metadata alongside all days (including empty days)."""
    total_days, existing_days = _ensure_trip_days(plan)

    items = PlanItinerary.objects.filter(travel_plan=plan).order_by(
        "day_number", "order_in_day", "id"
    )
    serialized_items = PlanItinerarySerializer(
        items, many=True, context={"request": request, "travel_plan": plan}
    ).data

    grouped = {day: [] for day in range(1, total_days + 1)}
    for item_data in serialized_items:
        day_num = item_data.get("day_number") or 1
        grouped.setdefault(day_num, []).append(item_data)

    days = []
    for day_num in range(1, total_days + 1):
        trip_day = existing_days.get(day_num)
        days.append(
            {
                "id": trip_day.id if trip_day else None,
                "day_number": day_num,
                "date": trip_day.date.isoformat() if (trip_day and trip_day.date) else None,
                "description": trip_day.description if trip_day else "",
                "items": grouped.get(day_num, []),
            }
        )

    return {
        "plan": TravelPlanSerializer(plan, context={"request": request}).data,
        "total_days": total_days,
        "days": days,
    }


def _resolve_plan_for_read(request, plan_id):
    """Resolve trip and verify owner, collaborator, public, or share-token read access."""
    try:
        plan = TravelPlan.objects.get(id=plan_id)
    except TravelPlan.DoesNotExist:
        return None, status.HTTP_404_NOT_FOUND

    _, has_access = get_trip_with_access(request, plan_id)
    if has_access:
        return plan, None

    share_token = request.query_params.get("token")
    if share_token and str(plan.share_token) == str(share_token):
        return plan, None

    return None, status.HTTP_403_FORBIDDEN


def _normalize_item_payload(raw_data):
    """Normalize optional activity alias and empty time/date strings."""
    payload = raw_data.copy()
    if not payload.get("name") and payload.get("activity"):
        payload["name"] = payload.get("activity")
    if payload.get("start_time") == "":
        payload["start_time"] = None
    if payload.get("end_time") == "":
        payload["end_time"] = None
    return payload


class DayPlannerOverviewView(APIView):
    """Return full day-wise itinerary breakdown and trip permissions for a plan."""

    permission_classes = [AllowAny]

    def get(self, request, plan_id):
        plan, err_status = _resolve_plan_for_read(request, plan_id)
        if err_status == status.HTTP_404_NOT_FOUND:
            return Response(
                {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
            )
        if err_status == status.HTTP_403_FORBIDDEN:
            return Response(
                {"error": "Access denied"}, status=status.HTTP_403_FORBIDDEN
            )
        return Response(_build_day_planner_payload(request, plan))


class TripDayListCreateView(APIView):
    """List TripDays, add a new TripDay, or resize total_days for a trip."""

    permission_classes = [AllowAny]

    def get(self, request, plan_id):
        plan, err_status = _resolve_plan_for_read(request, plan_id)
        if err_status == status.HTTP_404_NOT_FOUND:
            return Response(
                {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
            )
        if err_status == status.HTTP_403_FORBIDDEN:
            return Response(
                {"error": "Access denied"}, status=status.HTTP_403_FORBIDDEN
            )

        _ensure_trip_days(plan)
        days = TripDay.objects.filter(travel_plan=plan).prefetch_related("activities").order_by(
            "day_number"
        )
        serializer = TripDaySerializer(
            days, many=True, context={"request": request, "travel_plan": plan}
        )
        return Response(serializer.data)

    def post(self, request, plan_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            plan = TravelPlan.objects.get(id=plan_id)
        except TravelPlan.DoesNotExist:
            return Response(
                {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
            )

        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        payload = request.data.copy()
        if payload.get("date") == "":
            payload["date"] = None
        if not payload.get("day_number"):
            max_day = (
                TripDay.objects.filter(travel_plan=plan)
                .aggregate(max_day=Max("day_number"))
                .get("max_day")
                or plan.total_days
                or 0
            )
            payload["day_number"] = max_day + 1

        serializer = TripDaySerializer(
            data=payload, context={"request": request, "travel_plan": plan}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            day = serializer.save(travel_plan=plan)
            if day.day_number > (plan.total_days or 1):
                plan.total_days = day.day_number
            plan.save()

        return Response(
            TripDaySerializer(
                day, context={"request": request, "travel_plan": plan}
            ).data,
            status=status.HTTP_201_CREATED,
        )

    def patch(self, request, plan_id):
        """Resize total_days for a trip, creating/pruning TripDay records safely."""
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            plan = TravelPlan.objects.get(id=plan_id)
        except TravelPlan.DoesNotExist:
            return Response(
                {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
            )

        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        try:
            total_days = int(request.data.get("total_days"))
        except (TypeError, ValueError):
            return Response(
                {"error": "total_days must be an integer"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if total_days < 1 or total_days > 30:
            return Response(
                {"error": "total_days must be between 1 and 30"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            target_day_obj, _ = TripDay.objects.get_or_create(
                travel_plan=plan, day_number=total_days
            )
            existing_names = set(
                PlanItinerary.objects.filter(travel_plan=plan, day_number=total_days)
                .values_list("name", flat=True)
            )
            existing_names_lower = {n.strip().lower() for n in existing_names}

            overflow_items = list(
                PlanItinerary.objects.filter(travel_plan=plan, day_number__gt=total_days)
                .order_by("day_number", "order_in_day", "id")
            )
            if overflow_items:
                last_item = (
                    PlanItinerary.objects.filter(travel_plan=plan, day_number=total_days)
                    .order_by("-order_in_day")
                    .first()
                )
                next_order = (last_item.order_in_day + 1) if last_item else 0
                to_update = []
                to_delete_ids = []
                for item in overflow_items:
                    norm_name = item.name.strip().lower()
                    if norm_name in existing_names_lower:
                        to_delete_ids.append(item.id)
                        continue
                    existing_names_lower.add(norm_name)
                    item.day_number = total_days
                    item.trip_day = target_day_obj
                    item.order_in_day = next_order
                    next_order += 1
                    to_update.append(item)

                if to_update:
                    PlanItinerary.objects.bulk_update(
                        to_update, ["day_number", "trip_day", "order_in_day"]
                    )
                if to_delete_ids:
                    PlanItinerary.objects.filter(id__in=to_delete_ids).delete()

            TripDay.objects.filter(travel_plan=plan, day_number__gt=total_days).delete()
            for day_num in range(1, total_days + 1):
                TripDay.objects.get_or_create(travel_plan=plan, day_number=day_num)

            plan.total_days = total_days
            plan.save()

        return Response(_build_day_planner_payload(request, plan))


class TripDayDetailView(APIView):
    """Retrieve, update (date/description/day_number), or delete a single TripDay."""

    permission_classes = [AllowAny]

    def get(self, request, day_id):
        try:
            day = TripDay.objects.select_related("travel_plan").get(id=day_id)
        except TripDay.DoesNotExist:
            return Response(
                {"error": "Trip day not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan, err_status = _resolve_plan_for_read(request, day.travel_plan_id)
        if err_status:
            return Response(
                {"error": "Access denied"}, status=status.HTTP_403_FORBIDDEN
            )

        return Response(
            TripDaySerializer(
                day, context={"request": request, "travel_plan": plan}
            ).data
        )

    def patch(self, request, day_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            day = TripDay.objects.select_related("travel_plan").get(id=day_id)
        except TripDay.DoesNotExist:
            return Response(
                {"error": "Trip day not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan = day.travel_plan
        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        payload = request.data.copy()
        if payload.get("date") == "":
            payload["date"] = None

        old_day_number = day.day_number
        serializer = TripDaySerializer(
            day, data=payload, partial=True, context={"request": request, "travel_plan": plan}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            updated_day = serializer.save()
            if updated_day.day_number != old_day_number:
                PlanItinerary.objects.filter(trip_day=updated_day).update(
                    day_number=updated_day.day_number
                )
            if updated_day.day_number > (plan.total_days or 1):
                plan.total_days = updated_day.day_number
            plan.save()

        return Response(
            TripDaySerializer(
                updated_day, context={"request": request, "travel_plan": plan}
            ).data
        )

    def delete(self, request, day_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            day = TripDay.objects.select_related("travel_plan").get(id=day_id)
        except TripDay.DoesNotExist:
            return Response(
                {"error": "Trip day not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan = day.travel_plan
        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        remaining_count = TripDay.objects.filter(travel_plan=plan).count()
        if remaining_count <= 1:
            return Response(
                {"error": "A trip must have at least 1 day."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        deleted_num = day.day_number
        delete_items = request.query_params.get("delete_items") == "true"

        with transaction.atomic():
            if delete_items:
                PlanItinerary.objects.filter(travel_plan=plan, day_number=deleted_num).delete()
            else:
                fallback_num = deleted_num - 1 if deleted_num > 1 else 2
                fallback_day = TripDay.objects.get(
                    travel_plan=plan, day_number=fallback_num
                )
                existing_names = {
                    n.strip().lower()
                    for n in PlanItinerary.objects.filter(
                        travel_plan=plan, day_number=fallback_num
                    ).values_list("name", flat=True)
                }
                last_item = (
                    PlanItinerary.objects.filter(
                        travel_plan=plan, day_number=fallback_num
                    )
                    .order_by("-order_in_day")
                    .first()
                )
                next_order = (last_item.order_in_day + 1) if last_item else 0

                items_to_shift = list(
                    PlanItinerary.objects.filter(
                        travel_plan=plan, day_number=deleted_num
                    ).order_by("order_in_day", "id")
                )
                for item in items_to_shift:
                    if item.name.strip().lower() in existing_names:
                        item.delete()
                        continue
                    existing_names.add(item.name.strip().lower())
                    item.day_number = fallback_num
                    item.trip_day = fallback_day
                    item.order_in_day = next_order
                    item.save(update_fields=["day_number", "trip_day", "order_in_day", "updated_at"])
                    next_order += 1

            day.delete()

            # Shift subsequent days down to keep day numbers contiguous (1..N)
            subsequent_days = list(
                TripDay.objects.filter(travel_plan=plan, day_number__gt=deleted_num).order_by(
                    "day_number"
                )
            )
            for s_day in subsequent_days:
                new_num = s_day.day_number - 1
                s_day.day_number = new_num
                s_day.save(update_fields=["day_number", "updated_at"])
                PlanItinerary.objects.filter(trip_day=s_day).update(day_number=new_num)

            plan.total_days = TripDay.objects.filter(travel_plan=plan).count()
            plan.save()

        return Response(_build_day_planner_payload(request, plan))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def auto_organize_trip_days(request, plan_id):
    """Automatically distribute a trip's existing stops across trip days."""
    try:
        plan = TravelPlan.objects.get(id=plan_id)
    except TravelPlan.DoesNotExist:
        return Response(
            {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
        )

    if not is_trip_editor(request.user, plan):
        return Response(
            {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
        )

    requested_days = request.data.get("total_days")
    if requested_days is not None:
        try:
            num_days = int(requested_days)
        except (TypeError, ValueError):
            return Response(
                {"error": "total_days must be an integer"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if num_days < 1 or num_days > 30:
            return Response(
                {"error": "total_days must be between 1 and 30"},
                status=status.HTTP_400_BAD_REQUEST,
            )
    else:
        num_days = max(1, plan.total_days or 3)

    with transaction.atomic():
        plan.total_days = num_days
        for d in range(1, num_days + 1):
            TripDay.objects.get_or_create(travel_plan=plan, day_number=d)
        TripDay.objects.filter(travel_plan=plan, day_number__gt=num_days).delete()
        day_map = {
            d.day_number: d for d in TripDay.objects.filter(travel_plan=plan)
        }

        stops = list(
            PlanItinerary.objects.filter(travel_plan=plan).order_by(
                "day_number", "order_in_day", "distance", "id"
            )
        )
        if stops:
            per_day = max(1, len(stops) // num_days)
            day_counters = {d: 0 for d in range(1, num_days + 1)}
            seen_per_day = {d: set() for d in range(1, num_days + 1)}

            for idx, stop in enumerate(stops):
                target_day = min(num_days, (idx // per_day) + 1)
                norm_name = stop.name.strip().lower()
                # Avoid creating duplicate names on the same day during auto-distribution
                if norm_name in seen_per_day[target_day]:
                    alt_day = next(
                        (d for d in range(1, num_days + 1) if norm_name not in seen_per_day[d]),
                        target_day,
                    )
                    target_day = alt_day

                seen_per_day[target_day].add(norm_name)
                stop.day_number = target_day
                stop.trip_day = day_map[target_day]
                stop.order_in_day = day_counters[target_day]
                day_counters[target_day] += 1

            PlanItinerary.objects.bulk_update(
                stops, ["day_number", "trip_day", "order_in_day"]
            )

        plan.save()

    return Response(_build_day_planner_payload(request, plan))


class DayPlannerItemCreateView(APIView):
    """List activities for a trip or create a new activity on a specific day."""

    permission_classes = [AllowAny]
    parser_classes = [CamelCaseJSONParser, MultiPartParser, FormParser, JSONParser]

    def get(self, request, plan_id):
        plan, err_status = _resolve_plan_for_read(request, plan_id)
        if err_status == status.HTTP_404_NOT_FOUND:
            return Response(
                {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
            )
        if err_status == status.HTTP_403_FORBIDDEN:
            return Response(
                {"error": "Access denied"}, status=status.HTTP_403_FORBIDDEN
            )

        day_filter = request.query_params.get("day_number")
        qs = PlanItinerary.objects.filter(travel_plan=plan)
        if day_filter:
            try:
                qs = qs.filter(day_number=int(day_filter))
            except ValueError:
                return Response(
                    {"error": "day_number must be an integer"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        items = qs.order_by("day_number", "order_in_day", "id")
        return Response(
            PlanItinerarySerializer(
                items, many=True, context={"request": request, "travel_plan": plan}
            ).data
        )

    def post(self, request, plan_id=None, day_id=None):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        payload = _normalize_item_payload(request.data)
        if day_id is not None:
            try:
                trip_day = TripDay.objects.select_related("travel_plan").get(id=day_id)
            except TripDay.DoesNotExist:
                return Response(
                    {"error": "Trip day not found"}, status=status.HTTP_404_NOT_FOUND
                )
            plan = trip_day.travel_plan
            payload["day_number"] = trip_day.day_number
        else:
            try:
                plan = TravelPlan.objects.get(id=plan_id)
            except TravelPlan.DoesNotExist:
                return Response(
                    {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
                )

        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        serializer = PlanItinerarySerializer(
            data=payload, context={"request": request, "travel_plan": plan}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        day_number = max(1, serializer.validated_data.get("day_number", 1))
        last_item = (
            PlanItinerary.objects.filter(travel_plan=plan, day_number=day_number)
            .order_by("-order_in_day")
            .first()
        )
        next_order = (last_item.order_in_day + 1) if last_item else 0

        with transaction.atomic():
            trip_day_obj, _ = TripDay.objects.get_or_create(
                travel_plan=plan, day_number=day_number
            )
            item = serializer.save(
                travel_plan=plan,
                trip_day=trip_day_obj,
                day_number=day_number,
                order_in_day=next_order,
            )
            if day_number > (plan.total_days or 1):
                plan.total_days = day_number
            plan.save()

        return Response(
            PlanItinerarySerializer(
                item, context={"request": request, "travel_plan": plan}
            ).data,
            status=status.HTTP_201_CREATED,
        )


class DayPlannerItemDetailView(APIView):
    """Retrieve, update, or delete a single day-planner activity."""

    permission_classes = [AllowAny]
    parser_classes = [CamelCaseJSONParser, MultiPartParser, FormParser, JSONParser]

    def get(self, request, item_id):
        try:
            item = PlanItinerary.objects.select_related("travel_plan").get(id=item_id)
        except PlanItinerary.DoesNotExist:
            return Response(
                {"error": "Itinerary item not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan, err_status = _resolve_plan_for_read(request, item.travel_plan_id)
        if err_status:
            return Response(
                {"error": "Access denied"}, status=status.HTTP_403_FORBIDDEN
            )

        return Response(
            PlanItinerarySerializer(
                item, context={"request": request, "travel_plan": plan}
            ).data
        )

    def patch(self, request, item_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            item = PlanItinerary.objects.select_related("travel_plan").get(id=item_id)
        except PlanItinerary.DoesNotExist:
            return Response(
                {"error": "Itinerary item not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan = item.travel_plan
        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        payload = _normalize_item_payload(request.data)
        old_day = item.day_number

        serializer = PlanItinerarySerializer(
            item,
            data=payload,
            partial=True,
            context={"request": request, "travel_plan": plan},
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        new_day = max(1, serializer.validated_data.get("day_number", old_day))

        with transaction.atomic():
            target_trip_day, _ = TripDay.objects.get_or_create(
                travel_plan=plan, day_number=new_day
            )
            save_kwargs = {"day_number": new_day, "trip_day": target_trip_day}
            if new_day != old_day and "order_in_day" not in payload:
                last_item = (
                    PlanItinerary.objects.filter(travel_plan=plan, day_number=new_day)
                    .order_by("-order_in_day")
                    .first()
                )
                save_kwargs["order_in_day"] = (
                    (last_item.order_in_day + 1) if last_item else 0
                )

            updated_item = serializer.save(**save_kwargs)
            if new_day != old_day:
                _resequence_day(plan, old_day)
            if new_day > (plan.total_days or 1):
                plan.total_days = new_day
            plan.save()

        return Response(
            PlanItinerarySerializer(
                updated_item, context={"request": request, "travel_plan": plan}
            ).data
        )

    def delete(self, request, item_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            item = PlanItinerary.objects.select_related("travel_plan").get(id=item_id)
        except PlanItinerary.DoesNotExist:
            return Response(
                {"error": "Itinerary item not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan = item.travel_plan
        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        day_number = item.day_number
        with transaction.atomic():
            item.delete()
            _resequence_day(plan, day_number)
            plan.save()

        return Response(
            {"message": "Itinerary item deleted"}, status=status.HTTP_200_OK
        )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def move_day_planner_item(request, item_id):
    """Move an activity to another day (and optional position), preventing duplicates."""
    try:
        item = PlanItinerary.objects.select_related("travel_plan").get(id=item_id)
    except PlanItinerary.DoesNotExist:
        return Response(
            {"error": "Itinerary item not found"}, status=status.HTTP_404_NOT_FOUND
        )

    plan = item.travel_plan
    if not is_trip_editor(request.user, plan):
        return Response(
            {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
        )

    serializer = MoveDayActivitySerializer(data=request.data)
    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    target_day_id = serializer.validated_data.get("target_day_id")
    target_day_number = serializer.validated_data.get("target_day_number")
    target_order = serializer.validated_data.get("target_order")

    if target_day_id is not None:
        try:
            target_trip_day = TripDay.objects.get(id=target_day_id, travel_plan=plan)
        except TripDay.DoesNotExist:
            return Response(
                {"error": "Target trip day not found for this trip"},
                status=status.HTTP_404_NOT_FOUND,
            )
        target_day_number = target_trip_day.day_number
    else:
        target_trip_day = None

    # Prevent duplicate activities on the target day
    duplicate_exists = (
        PlanItinerary.objects.filter(
            travel_plan=plan,
            day_number=target_day_number,
            name__iexact=item.name.strip(),
        )
        .exclude(pk=item.pk)
        .exists()
    )
    if duplicate_exists:
        return Response(
            {
                "error": f"Activity '{item.name}' already exists on Day {target_day_number}."
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    old_day_number = item.day_number

    with transaction.atomic():
        if target_trip_day is None:
            target_trip_day, _ = TripDay.objects.get_or_create(
                travel_plan=plan, day_number=target_day_number
            )

        dest_items = list(
            PlanItinerary.objects.filter(travel_plan=plan, day_number=target_day_number)
            .exclude(pk=item.pk)
            .order_by("order_in_day", "id")
        )
        insert_idx = (
            len(dest_items)
            if target_order is None
            else max(0, min(target_order, len(dest_items)))
        )

        item.day_number = target_day_number
        item.trip_day = target_trip_day
        dest_items.insert(insert_idx, item)

        for idx, obj in enumerate(dest_items):
            obj.order_in_day = idx
        PlanItinerary.objects.bulk_update(
            dest_items, ["day_number", "trip_day", "order_in_day"]
        )

        if old_day_number != target_day_number:
            _resequence_day(plan, old_day_number)
        if target_day_number > (plan.total_days or 1):
            plan.total_days = target_day_number
        plan.save()

    return Response(_build_day_planner_payload(request, plan))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def reorder_day_planner_items(request, plan_id):
    """Bulk-update day_number and order_in_day for items within a trip."""
    try:
        plan = TravelPlan.objects.get(id=plan_id)
    except TravelPlan.DoesNotExist:
        return Response(
            {"error": "Travel plan not found"}, status=status.HTTP_404_NOT_FOUND
        )

    if not is_trip_editor(request.user, plan):
        return Response(
            {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
        )

    serializer = DayPlanReorderSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    updates = serializer.validated_data["items"]
    item_ids = [entry["id"] for entry in updates]
    items_by_id = {
        obj.id: obj
        for obj in PlanItinerary.objects.filter(travel_plan=plan, id__in=item_ids)
    }

    if len(items_by_id) != len(set(item_ids)):
        return Response(
            {"error": "One or more itinerary items do not belong to this travel plan"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Check resulting day assignments for duplicate activity names
    new_day_map = {entry["id"]: entry["day_number"] for entry in updates}
    seen_per_day = {}
    for obj in PlanItinerary.objects.filter(travel_plan=plan):
        effective_day = new_day_map.get(obj.id, obj.day_number)
        norm_name = obj.name.strip().lower()
        day_names = seen_per_day.setdefault(effective_day, set())
        if norm_name in day_names:
            return Response(
                {
                    "error": f"Duplicate activity '{obj.name}' is not allowed on Day {effective_day}."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        day_names.add(norm_name)

    max_day = plan.total_days or 1
    with transaction.atomic():
        for entry in updates:
            max_day = max(max_day, entry["day_number"])

        for d in range(1, max_day + 1):
            TripDay.objects.get_or_create(travel_plan=plan, day_number=d)
        trip_day_map = {
            d.day_number: d for d in TripDay.objects.filter(travel_plan=plan)
        }

        to_update = []
        for entry in updates:
            obj = items_by_id[entry["id"]]
            obj.day_number = entry["day_number"]
            obj.trip_day = trip_day_map[entry["day_number"]]
            obj.order_in_day = entry["order_in_day"]
            to_update.append(obj)

        if to_update:
            PlanItinerary.objects.bulk_update(
                to_update, ["day_number", "trip_day", "order_in_day"]
            )
        if max_day > (plan.total_days or 1):
            plan.total_days = max_day
        plan.save()

    return Response(_build_day_planner_payload(request, plan))


# Backward-compatible alias
update_trip_days = TripDayListCreateView.as_view()
