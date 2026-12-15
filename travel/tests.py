from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from .models import PlanItinerary, TravelPlan, TripBudget, TripDay, TripExpense

User = get_user_model()


class DayPlannerAPITests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="owner", email="owner@example.com", password="Password123!"
        )
        self.collaborator = User.objects.create_user(
            username="collab", email="collab@example.com", password="Password123!"
        )
        self.stranger = User.objects.create_user(
            username="stranger", email="stranger@example.com", password="Password123!"
        )
        self.plan = TravelPlan.objects.create(
            user=self.owner,
            start_location="Kochi",
            destination="Munnar",
            total_days=3,
            is_public=False,
        )
        self.plan.collaborators.add(self.collaborator)

        self.item1 = PlanItinerary.objects.create(
            travel_plan=self.plan,
            name="Fort Kochi",
            description="Morning walk",
            latitude=9.9658,
            longitude=76.2421,
            day_number=1,
            order_in_day=0,
            activity_type="sightseeing",
        )
        self.item2 = PlanItinerary.objects.create(
            travel_plan=self.plan,
            name="Tea Museum",
            description="Afternoon visit",
            latitude=10.0889,
            longitude=77.0595,
            day_number=2,
            order_in_day=0,
            activity_type="sightseeing",
        )
        self.client = APIClient(HTTP_HOST="localhost")

    def test_trip_day_crud_and_permissions(self):
        self.client.force_authenticate(user=self.collaborator)
        res = self.client.get(f"/api/travel/plans/{self.plan.id}/days/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.json()), 3)

        # Create Day 4 with date & description
        add_day = self.client.post(
            f"/api/travel/plans/{self.plan.id}/days/",
            {"date": "2026-12-20", "description": "Departure day"},
            format="json",
        )
        self.assertEqual(add_day.status_code, status.HTTP_201_CREATED)
        day4_id = add_day.json()["id"]
        self.assertEqual(add_day.json()["dayNumber"], 4)

        # Update Day 4
        upd = self.client.patch(
            f"/api/travel/days/{day4_id}/",
            {"description": "Updated departure"},
            format="json",
        )
        self.assertEqual(upd.status_code, status.HTTP_200_OK)
        self.assertEqual(upd.json()["description"], "Updated departure")

        # Delete Day 4
        del_res = self.client.delete(f"/api/travel/days/{day4_id}/")
        self.assertEqual(del_res.status_code, status.HTTP_200_OK)
        self.assertEqual(del_res.json()["totalDays"], 3)

    def test_activity_duration_move_and_duplicate_prevention(self):
        self.client.force_authenticate(user=self.owner)
        create_res = self.client.post(
            f"/api/travel/plans/{self.plan.id}/day-planner/items/",
            {
                "name": "Echo Point",
                "dayNumber": 1,
                "activityType": "sightseeing",
                "startTime": "10:00",
                "endTime": "11:30",
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(create_res.json()["estimatedDuration"], 90)
        created_id = create_res.json()["id"]

        # Duplicate on same day rejected
        dup_res = self.client.post(
            f"/api/travel/plans/{self.plan.id}/day-planner/items/",
            {"name": "echo point", "dayNumber": 1},
            format="json",
        )
        self.assertEqual(dup_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Move to Day 2 works
        move_res = self.client.post(
            f"/api/travel/day-planner/items/{created_id}/move/",
            {"targetDayNumber": 2, "targetOrder": 0},
            format="json",
        )
        self.assertEqual(move_res.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [i["id"] for i in move_res.json()["days"][1]["items"]],
            [created_id, self.item2.id],
        )

        # Moving item1 to Day 2 if same-name duplicate exists is rejected
        dup_item = PlanItinerary.objects.create(
            travel_plan=self.plan, name="Fort Kochi", day_number=2, order_in_day=2
        )
        move_dup = self.client.post(
            f"/api/travel/day-planner/items/{self.item1.id}/move/",
            {"targetDayNumber": 2},
            format="json",
        )
        self.assertEqual(move_dup.status_code, status.HTTP_400_BAD_REQUEST)
        dup_item.delete()

    def test_auto_organize_and_privacy(self):
        self.client.force_authenticate(user=self.stranger)
        self.assertEqual(
            self.client.get(f"/api/travel/plans/{self.plan.id}/day-planner/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

        self.client.force_authenticate(user=self.owner)
        org_res = self.client.post(
            f"/api/travel/plans/{self.plan.id}/days/auto-organize/",
            {"totalDays": 2},
            format="json",
        )
        self.assertEqual(org_res.status_code, status.HTTP_200_OK)
        self.assertEqual(org_res.json()["totalDays"], 2)
        self.assertEqual(TripDay.objects.filter(travel_plan=self.plan).count(), 2)


class TripBudgetAPITests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="budget_owner", email="bo@example.com", password="Password123!"
        )
        self.collaborator = User.objects.create_user(
            username="budget_collab", email="bc@example.com", password="Password123!"
        )
        self.stranger = User.objects.create_user(
            username="budget_stranger", email="bs@example.com", password="Password123!"
        )
        self.plan = TravelPlan.objects.create(
            user=self.owner,
            start_location="Kochi",
            destination="Goa",
            total_days=2,
            is_public=False,
        )
        self.plan.collaborators.add(self.collaborator)
        self.day1 = TripDay.objects.create(travel_plan=self.plan, day_number=1)
        self.client = APIClient(HTTP_HOST="localhost")

    def test_budget_and_expenses_collaborative_flow(self):
        self.client.force_authenticate(user=self.owner)
        budget_res = self.client.patch(
            f"/api/travel/plans/{self.plan.id}/budget/",
            {"totalBudget": "1000.00", "currency": "INR", "notes": "Weekend trip"},
            format="json",
        )
        self.assertEqual(budget_res.status_code, status.HTTP_200_OK)
        self.assertEqual(budget_res.json()["budget"]["currency"], "INR")

        # Collaborator cannot edit owner's overall trip budget
        self.client.force_authenticate(user=self.collaborator)
        collab_budget_res = self.client.patch(
            f"/api/travel/plans/{self.plan.id}/budget/",
            {"totalBudget": "5000.00"},
            format="json",
        )
        self.assertEqual(collab_budget_res.status_code, status.HTTP_403_FORBIDDEN)

        # Collaborator records expenses chronologically
        exp1 = self.client.post(
            f"/api/travel/plans/{self.plan.id}/expenses/",
            {
                "title": "Flight Tickets",
                "description": "Round trip",
                "amount": "400.00",
                "currency": "INR",
                "category": "flights",
                "expenseDate": "2026-12-12",
                "tripDay": self.day1.id,
            },
            format="json",
        )
        self.assertEqual(exp1.status_code, status.HTTP_201_CREATED)
        exp_id = exp1.json()["id"]

        overview = self.client.get(f"/api/travel/plans/{self.plan.id}/budget/").json()
        self.assertFalse(overview["plan"]["canManageBudget"])
        self.assertTrue(overview["plan"]["canEdit"])
        self.assertEqual(overview["summary"]["totalExpenses"], 400.0)
        self.assertEqual(overview["summary"]["remainingBudget"], 600.0)
        self.assertEqual(overview["summary"]["percentageSpent"], 40.0)
        self.assertEqual(len(overview["summary"]["categoryBreakdown"]), 8)

        # Summary endpoints
        self.assertEqual(
            self.client.get(f"/api/travel/plans/{self.plan.id}/budget/summary/").status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.get(f"/api/travel/plans/{self.plan.id}/budget/categories/").status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.get(f"/api/travel/plans/{self.plan.id}/budget/members/").status_code,
            status.HTTP_200_OK,
        )

        # Stranger blocked on private trip, read-only on public
        self.client.force_authenticate(user=self.stranger)
        self.assertEqual(
            self.client.get(f"/api/travel/plans/{self.plan.id}/budget/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.plan.is_public = True
        self.plan.save()
        pub_overview = self.client.get(f"/api/travel/plans/{self.plan.id}/budget/")
        self.assertEqual(pub_overview.status_code, status.HTTP_200_OK)
        self.assertFalse(pub_overview.json()["plan"]["canEdit"])
        self.assertEqual(
            self.client.delete(f"/api/travel/expenses/{exp_id}/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
