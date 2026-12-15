from decimal import Decimal
from django.db import transaction
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .day_planner_views import _ensure_trip_days, _resolve_plan_for_read, is_trip_editor
from .models import TravelPlan, TripBudget, TripDay, TripExpense
from .serializers import (
    TravelPlanSerializer,
    TripBudgetSerializer,
    TripDaySerializer,
    TripExpenseSerializer,
)

CATEGORY_LABELS = dict(TripExpense.CATEGORY_CHOICES)


def _build_budget_summary(plan, budget_obj):
    """Aggregate actual spending vs. budget, by category, day, and member."""
    all_expenses = list(
        TripExpense.objects.filter(travel_plan=plan)
        .select_related("trip_day", "paid_by", "created_by")
        .order_by("-expense_date", "-created_at", "-id")
    )

    total_budget = Decimal(budget_obj.total_budget) if budget_obj else Decimal("0.00")
    total_spent = sum((e.amount for e in all_expenses), Decimal("0.00"))
    remaining_budget = total_budget - total_spent
    percent_used = (
        round(float((total_spent / total_budget) * 100), 1)
        if total_budget > 0
        else (100.0 if total_spent > 0 else 0.0)
    )
    is_over_budget = total_budget > 0 and total_spent > total_budget

    # Category breakdown (always return all categories in stable order)
    cat_totals = {key: {"amount": Decimal("0.00"), "count": 0} for key, _ in TripExpense.CATEGORY_CHOICES}
    for exp in all_expenses:
        bucket = cat_totals.setdefault(exp.category, {"amount": Decimal("0.00"), "count": 0})
        bucket["amount"] += exp.amount
        bucket["count"] += 1

    category_breakdown = []
    for key, label in TripExpense.CATEGORY_CHOICES:
        amt = cat_totals[key]["amount"]
        pct = round(float((amt / total_spent) * 100), 1) if total_spent > 0 else 0.0
        category_breakdown.append(
            {
                "category": key,
                "label": label,
                "amount": float(amt),
                "count": cat_totals[key]["count"],
                "percentage": pct,
            }
        )

    # Daily spending breakdown
    day_totals = {}
    unassigned_total = Decimal("0.00")
    unassigned_count = 0
    for exp in all_expenses:
        if exp.trip_day_id and exp.trip_day:
            dn = exp.trip_day.day_number
            entry = day_totals.setdefault(dn, {"amount": Decimal("0.00"), "count": 0})
            entry["amount"] += exp.amount
            entry["count"] += 1
        else:
            unassigned_total += exp.amount
            unassigned_count += 1

    trip_days = list(TripDay.objects.filter(travel_plan=plan).order_by("day_number"))
    daily_breakdown = [
        {
            "day_id": d.id,
            "day_number": d.day_number,
            "label": f"Day {d.day_number}",
            "date": d.date.isoformat() if d.date else None,
            "amount": float(day_totals.get(d.day_number, {}).get("amount", Decimal("0.00"))),
            "count": day_totals.get(d.day_number, {}).get("count", 0),
        }
        for d in trip_days
    ]
    if unassigned_count > 0:
        daily_breakdown.append(
            {
                "day_id": None,
                "day_number": None,
                "label": "General",
                "date": None,
                "amount": float(unassigned_total),
                "count": unassigned_count,
            }
        )

    # Member / payer breakdown for collaborative trips
    member_totals = {}
    for exp in all_expenses:
        payer = exp.paid_by or exp.created_by
        key = payer.id if payer else "unassigned"
        username = payer.username if payer else "Unassigned"
        entry = member_totals.setdefault(
            key, {"user_id": payer.id if payer else None, "username": username, "amount": Decimal("0.00"), "count": 0}
        )
        entry["amount"] += exp.amount
        entry["count"] += 1

    member_breakdown = [
        {
            "user_id": entry["user_id"],
            "username": entry["username"],
            "amount": float(entry["amount"]),
            "count": entry["count"],
            "percentage": round(float((entry["amount"] / total_spent) * 100), 1)
            if total_spent > 0
            else 0.0,
        }
        for entry in member_totals.values()
    ]
    member_breakdown.sort(key=lambda x: x["amount"], reverse=True)

    return {
        "total_budget": float(total_budget),
        "total_spent": float(total_spent),
        "remaining_budget": float(remaining_budget),
        "percent_used": percent_used,
        "is_over_budget": is_over_budget,
        "expense_count": len(all_expenses),
        "category_breakdown": category_breakdown,
        "daily_breakdown": daily_breakdown,
        "member_breakdown": member_breakdown,
    }


def _build_budget_overview_payload(request, plan, expenses_qs=None):
    """Assemble full budget, summary charts data, days, and expenses payload."""
    _ensure_trip_days(plan)
    budget_obj = getattr(plan, "budget", None)
    if budget_obj is None:
        budget_data = {
            "id": None,
            "travel_plan": plan.id,
            "total_budget": "0.00",
            "currency": "USD",
            "notes": "",
            "updated_by": None,
            "updated_by_username": None,
            "created_at": None,
            "updated_at": None,
        }
    else:
        budget_data = TripBudgetSerializer(budget_obj, context={"request": request}).data

    if expenses_qs is None:
        expenses_qs = TripExpense.objects.filter(travel_plan=plan).select_related(
            "trip_day", "paid_by", "created_by"
        )

    days = TripDay.objects.filter(travel_plan=plan).order_by("day_number")
    day_options = [
        {
            "id": d.id,
            "day_number": d.day_number,
            "date": d.date.isoformat() if d.date else None,
        }
        for d in days
    ]

    return {
        "plan": TravelPlanSerializer(plan, context={"request": request}).data,
        "budget": budget_data,
        "summary": _build_budget_summary(plan, budget_obj),
        "days": day_options,
        "expenses": TripExpenseSerializer(
            expenses_qs, many=True, context={"request": request, "travel_plan": plan}
        ).data,
    }


def _filter_expenses(plan, query_params):
    qs = TripExpense.objects.filter(travel_plan=plan).select_related(
        "trip_day", "paid_by", "created_by"
    )
    category = query_params.get("category")
    trip_day = query_params.get("trip_day")
    paid_by = query_params.get("paid_by")

    if category and category != "all":
        qs = qs.filter(category=category)
    if trip_day == "general":
        qs = qs.filter(trip_day__isnull=True)
    elif trip_day:
        try:
            qs = qs.filter(trip_day_id=int(trip_day))
        except ValueError:
            pass
    if paid_by:
        try:
            qs = qs.filter(paid_by_id=int(paid_by))
        except ValueError:
            pass
    return qs


class TripBudgetOverviewView(APIView):
    """Retrieve or configure overall budget & currency for a TravelPlan."""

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

        filtered_expenses = _filter_expenses(plan, request.query_params)
        return Response(_build_budget_overview_payload(request, plan, filtered_expenses))

    def _upsert_budget(self, request, plan_id, partial):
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

        existing = getattr(plan, "budget", None)
        serializer = TripBudgetSerializer(
            existing,
            data=request.data,
            partial=partial,
            context={"request": request, "travel_plan": plan},
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            serializer.save(travel_plan=plan, updated_by=request.user)
            plan.save()

        return Response(_build_budget_overview_payload(request, plan))

    def put(self, request, plan_id):
        return self._upsert_budget(request, plan_id, partial=False)

    def patch(self, request, plan_id):
        return self._upsert_budget(request, plan_id, partial=True)


class TripExpenseListCreateView(APIView):
    """List expenses or add a new expense to a TravelPlan."""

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

        expenses = _filter_expenses(plan, request.query_params)
        return Response(
            TripExpenseSerializer(
                expenses, many=True, context={"request": request, "travel_plan": plan}
            ).data
        )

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
        if payload.get("expense_date") == "":
            payload["expense_date"] = None
        if payload.get("trip_day") == "":
            payload["trip_day"] = None
        if payload.get("paid_by") == "":
            payload["paid_by"] = None

        serializer = TripExpenseSerializer(
            data=payload, context={"request": request, "travel_plan": plan}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        paid_by = serializer.validated_data.get("paid_by") or request.user
        with transaction.atomic():
            expense = serializer.save(
                travel_plan=plan,
                created_by=request.user,
                paid_by=paid_by,
            )
            plan.save()

        return Response(
            TripExpenseSerializer(
                expense, context={"request": request, "travel_plan": plan}
            ).data,
            status=status.HTTP_201_CREATED,
        )


class TripExpenseDetailView(APIView):
    """Retrieve, update, or delete an individual trip expense."""

    permission_classes = [AllowAny]

    def get(self, request, expense_id):
        try:
            expense = TripExpense.objects.select_related(
                "travel_plan", "trip_day", "paid_by", "created_by"
            ).get(id=expense_id)
        except TripExpense.DoesNotExist:
            return Response(
                {"error": "Expense not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan, err_status = _resolve_plan_for_read(request, expense.travel_plan_id)
        if err_status:
            return Response(
                {"error": "Access denied"}, status=status.HTTP_403_FORBIDDEN
            )

        return Response(
            TripExpenseSerializer(
                expense, context={"request": request, "travel_plan": plan}
            ).data
        )

    def patch(self, request, expense_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            expense = TripExpense.objects.select_related("travel_plan").get(id=expense_id)
        except TripExpense.DoesNotExist:
            return Response(
                {"error": "Expense not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan = expense.travel_plan
        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        payload = request.data.copy()
        if payload.get("expense_date") == "":
            payload["expense_date"] = None
        if payload.get("trip_day") == "":
            payload["trip_day"] = None
        if payload.get("paid_by") == "":
            payload["paid_by"] = None

        serializer = TripExpenseSerializer(
            expense,
            data=payload,
            partial=True,
            context={"request": request, "travel_plan": plan},
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            updated = serializer.save()
            plan.save()

        return Response(
            TripExpenseSerializer(
                updated, context={"request": request, "travel_plan": plan}
            ).data
        )

    def delete(self, request, expense_id):
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication credentials were not provided."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            expense = TripExpense.objects.select_related("travel_plan").get(id=expense_id)
        except TripExpense.DoesNotExist:
            return Response(
                {"error": "Expense not found"}, status=status.HTTP_404_NOT_FOUND
            )

        plan = expense.travel_plan
        if not is_trip_editor(request.user, plan):
            return Response(
                {"error": "Permission denied"}, status=status.HTTP_403_FORBIDDEN
            )

        with transaction.atomic():
            expense.delete()
            plan.save()

        return Response({"message": "Expense deleted"}, status=status.HTTP_200_OK)
