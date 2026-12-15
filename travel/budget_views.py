from datetime import datetime
from decimal import Decimal
from django.db import transaction
from django.db.models import F
from djangorestframework_camel_case.parser import CamelCaseJSONParser
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .day_planner_views import _ensure_trip_days, _resolve_plan_for_read, is_trip_editor
from .models import TravelPlan, TripBudget, TripDay, TripExpense
from .serializers import (
    TravelPlanSerializer,
    TripBudgetSerializer,
    TripExpenseSerializer,
)


def is_trip_owner(user, plan):
    """Return True when the authenticated user is the owner of the trip."""
    return bool(user and user.is_authenticated and plan.user_id == user.id)


def _chronological_expenses_queryset(plan):
    """Return trip expenses in chronological order (oldest date first)."""
    return (
        TripExpense.objects.filter(travel_plan=plan)
        .select_related("trip_day", "paid_by", "created_by")
        .order_by(F("expense_date").asc(nulls_last=True), "created_at", "id")
    )


def _build_budget_summary(plan, budget_obj):
    """Aggregate spending vs. budget by category, day, month, and member."""
    all_expenses = list(_chronological_expenses_queryset(plan))

    total_budget = Decimal(budget_obj.total_budget) if budget_obj else Decimal("0.00")
    currency = budget_obj.currency if budget_obj else "USD"
    total_spent = sum((e.amount for e in all_expenses), Decimal("0.00"))
    remaining_budget = total_budget - total_spent
    percent_used = (
        round(float((total_spent / total_budget) * 100), 1)
        if total_budget > 0
        else (100.0 if total_spent > 0 else 0.0)
    )
    is_over_budget = total_budget > 0 and total_spent > total_budget

    # Category breakdown across all predefined categories
    cat_totals = {
        key: {"amount": Decimal("0.00"), "count": 0}
        for key, _ in TripExpense.CATEGORY_CHOICES
    }
    for exp in all_expenses:
        cat_key = "transportation" if exp.category == "transport" else exp.category
        bucket = cat_totals.setdefault(cat_key, {"amount": Decimal("0.00"), "count": 0})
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

    # Daily breakdown (by TripDay + dated expenses without a TripDay + General)
    day_totals = {}
    date_only_totals = {}
    unassigned_total = Decimal("0.00")
    unassigned_count = 0

    for exp in all_expenses:
        if exp.trip_day_id and exp.trip_day:
            dn = exp.trip_day.day_number
            entry = day_totals.setdefault(dn, {"amount": Decimal("0.00"), "count": 0})
            entry["amount"] += exp.amount
            entry["count"] += 1
        elif exp.expense_date:
            d_iso = exp.expense_date.isoformat()
            entry = date_only_totals.setdefault(
                d_iso, {"amount": Decimal("0.00"), "count": 0}
            )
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
    for d_iso in sorted(date_only_totals.keys()):
        entry = date_only_totals[d_iso]
        daily_breakdown.append(
            {
                "day_id": None,
                "day_number": None,
                "label": d_iso,
                "date": d_iso,
                "amount": float(entry["amount"]),
                "count": entry["count"],
            }
        )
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

    # Monthly breakdown from expense_date
    month_totals = {}
    undated_month_total = Decimal("0.00")
    undated_month_count = 0
    for exp in all_expenses:
        if exp.expense_date:
            month_key = exp.expense_date.strftime("%Y-%m")
            month_label = exp.expense_date.strftime("%B %Y")
            entry = month_totals.setdefault(
                month_key,
                {"month": month_key, "label": month_label, "amount": Decimal("0.00"), "count": 0},
            )
            entry["amount"] += exp.amount
            entry["count"] += 1
        else:
            undated_month_total += exp.amount
            undated_month_count += 1

    monthly_breakdown = []
    for month_key in sorted(month_totals.keys()):
        entry = month_totals[month_key]
        amt = entry["amount"]
        monthly_breakdown.append(
            {
                "month": entry["month"],
                "label": entry["label"],
                "amount": float(amt),
                "count": entry["count"],
                "percentage": round(float((amt / total_spent) * 100), 1)
                if total_spent > 0
                else 0.0,
            }
        )
    if undated_month_count > 0:
        monthly_breakdown.append(
            {
                "month": None,
                "label": "Undated",
                "amount": float(undated_month_total),
                "count": undated_month_count,
                "percentage": round(float((undated_month_total / total_spent) * 100), 1)
                if total_spent > 0
                else 0.0,
            }
        )

    # Member / payer breakdown
    member_totals = {}
    for exp in all_expenses:
        payer = exp.paid_by or exp.created_by
        key = payer.id if payer else "unassigned"
        username = payer.username if payer else "Unassigned"
        entry = member_totals.setdefault(
            key,
            {
                "user_id": payer.id if payer else None,
                "username": username,
                "amount": Decimal("0.00"),
                "count": 0,
            },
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
        "currency": currency,
        "total_budget": float(total_budget),
        "total_expenses": float(total_spent),
        "total_spent": float(total_spent),
        "remaining_budget": float(remaining_budget),
        "percentage_spent": percent_used,
        "percent_used": percent_used,
        "is_over_budget": is_over_budget,
        "expense_count": len(all_expenses),
        "category_breakdown": category_breakdown,
        "daily_breakdown": daily_breakdown,
        "monthly_breakdown": monthly_breakdown,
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
        expenses_qs = _chronological_expenses_queryset(plan)

    days = TripDay.objects.filter(travel_plan=plan).order_by("day_number")
    day_options = [
        {
            "id": d.id,
            "day_number": d.day_number,
            "date": d.date.isoformat() if d.date else None,
        }
        for d in days
    ]

    plan_data = TravelPlanSerializer(plan, context={"request": request}).data
    plan_data["can_manage_budget"] = is_trip_owner(request.user, plan)

    return {
        "plan": plan_data,
        "budget": budget_data,
        "summary": _build_budget_summary(plan, budget_obj),
        "days": day_options,
        "expenses": TripExpenseSerializer(
            expenses_qs, many=True, context={"request": request, "travel_plan": plan}
        ).data,
    }


def _filter_expenses(plan, query_params):
    qs = _chronological_expenses_queryset(plan)

    category = query_params.get("category")
    trip_day = query_params.get("trip_day")
    paid_by = query_params.get("paid_by") or query_params.get("member")
    exact_date = query_params.get("date")
    start_date = query_params.get("start_date")
    end_date = query_params.get("end_date")
    month = query_params.get("month")
    sort_order = query_params.get("sort")

    if category and category != "all":
        cat_norm = "transportation" if category == "transport" else category
        qs = qs.filter(category=cat_norm)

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

    if exact_date:
        try:
            parsed_date = datetime.strptime(exact_date, "%Y-%m-%d").date()
            qs = qs.filter(expense_date=parsed_date)
        except ValueError:
            pass

    if start_date:
        try:
            parsed_start = datetime.strptime(start_date, "%Y-%m-%d").date()
            qs = qs.filter(expense_date__gte=parsed_start)
        except ValueError:
            pass

    if end_date:
        try:
            parsed_end = datetime.strptime(end_date, "%Y-%m-%d").date()
            qs = qs.filter(expense_date__lte=parsed_end)
        except ValueError:
            pass

    if month:
        try:
            parsed_month = datetime.strptime(month, "%Y-%m")
            qs = qs.filter(
                expense_date__year=parsed_month.year,
                expense_date__month=parsed_month.month,
            )
        except ValueError:
            pass

    if sort_order == "desc":
        qs = qs.order_by(F("expense_date").desc(nulls_last=True), "-created_at", "-id")

    return qs


class TripBudgetOverviewView(APIView):
    """Retrieve budget overview (owner/collaborator/public) or configure budget (owner only)."""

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

        if not is_trip_owner(request.user, plan):
            return Response(
                {"error": "Only the trip owner can set or edit the overall trip budget."},
                status=status.HTTP_403_FORBIDDEN,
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

    def post(self, request, plan_id):
        return self._upsert_budget(request, plan_id, partial=False)

    def put(self, request, plan_id):
        return self._upsert_budget(request, plan_id, partial=False)

    def patch(self, request, plan_id):
        return self._upsert_budget(request, plan_id, partial=True)


class TripBudgetSummaryView(APIView):
    """Retrieve aggregated budget, category, daily, monthly, and member summaries."""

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

        budget_obj = getattr(plan, "budget", None)
        return Response(_build_budget_summary(plan, budget_obj))


class TripCategorySummaryView(APIView):
    """Retrieve category-wise spending summary for a trip."""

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

        budget_obj = getattr(plan, "budget", None)
        summary = _build_budget_summary(plan, budget_obj)
        return Response(
            {
                "currency": summary["currency"],
                "total_expenses": summary["total_expenses"],
                "categories": summary["category_breakdown"],
            }
        )


class TripMemberSummaryView(APIView):
    """Retrieve member-wise spending summary for a trip."""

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

        budget_obj = getattr(plan, "budget", None)
        summary = _build_budget_summary(plan, budget_obj)
        return Response(
            {
                "currency": summary["currency"],
                "total_expenses": summary["total_expenses"],
                "members": summary["member_breakdown"],
            }
        )


class TripExpenseListCreateView(APIView):
    """List filtered expenses chronologically or add an expense (owner or collaborator)."""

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
        if not payload.get("currency"):
            budget_obj = getattr(plan, "budget", None)
            payload["currency"] = budget_obj.currency if budget_obj else "USD"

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
    parser_classes = [CamelCaseJSONParser, MultiPartParser, FormParser, JSONParser]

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

    def _update_expense(self, request, expense_id, partial):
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
            partial=partial,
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

    def patch(self, request, expense_id):
        return self._update_expense(request, expense_id, partial=True)

    def put(self, request, expense_id):
        return self._update_expense(request, expense_id, partial=False)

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
