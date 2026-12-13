from django.db import transaction
from django.db.models import Max
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import PlanItinerary, TravelPlan
from .serializers import (
    DayPlanReorderSerializer,
    PlanItinerarySerializer,
    TravelPlanSerializer,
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


def _build_day_planner_payload(request, plan):
    """Serialize trip metadata alongside all days (including empty days)."""
    max_item_day = (
        PlanItinerary.objects.filter(travel_plan=plan)
        .aggregate(max_day=Max("day_number"))
        .get("max_day")
        or 1
    )
    total_days = max(plan.total_days or 1, max_item_day)

    items = PlanItinerary.objects.filter(travel_plan=plan).order_by(
        "day_number", "order_in_day", "id"
    )
    serialized_items = PlanItinerarySerializer(
        items, many=True, context={"request": request}
    ).data

    grouped = {day: [] for day in range(1, total_days + 1)}
    for item_data in serialized_items:
        day_num = item_data.get("day_number") or 1
        grouped.setdefault(day_num, []).append(item_data)

    days = [
        {"day_number": day_num, "items": grouped.get(day_num, [])}
        for day_num in range(1, total_days + 1)
    ]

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
    """Normalize optional activity alias and empty time strings."""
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


class DayPlannerItemCreateView(APIView):
    """Create a new stop or activity on a specific day of a trip."""

    permission_classes = [IsAuthenticated]

    def post(self, request, plan_id):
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

        payload = _normalize_item_payload(request.data)
        serializer = PlanItinerarySerializer(
            data=payload, context={"request": request}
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
            item = serializer.save(
                travel_plan=plan,
                day_number=day_number,
                order_in_day=next_order,
            )
            if day_number > (plan.total_days or 1):
                plan.total_days = day_number
            plan.save()

        return Response(
            PlanItinerarySerializer(item, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class DayPlannerItemDetailView(APIView):
    """Update or delete a single day-planner activity (owner or collaborator)."""

    permission_classes = [IsAuthenticated]

    def patch(self, request, item_id):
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
            item, data=payload, partial=True, context={"request": request}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        new_day = max(1, serializer.validated_data.get("day_number", old_day))

        with transaction.atomic():
            save_kwargs = {"day_number": new_day}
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
            PlanItinerarySerializer(updated_item, context={"request": request}).data
        )

    def delete(self, request, item_id):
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

    max_day = plan.total_days or 1
    to_update = []
    for entry in updates:
        obj = items_by_id[entry["id"]]
        obj.day_number = entry["day_number"]
        obj.order_in_day = entry["order_in_day"]
        max_day = max(max_day, entry["day_number"])
        to_update.append(obj)

    with transaction.atomic():
        if to_update:
            PlanItinerary.objects.bulk_update(to_update, ["day_number", "order_in_day"])
        if max_day > (plan.total_days or 1):
            plan.total_days = max_day
        plan.save()

    return Response(_build_day_planner_payload(request, plan))


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def update_trip_days(request, plan_id):
    """Update total_days for a trip, moving overflow items to the final day."""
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
            for idx, item in enumerate(overflow_items):
                item.day_number = total_days
                item.order_in_day = next_order + idx
            PlanItinerary.objects.bulk_update(
                overflow_items, ["day_number", "order_in_day"]
            )

        plan.total_days = total_days
        plan.save()

    return Response(_build_day_planner_payload(request, plan))
