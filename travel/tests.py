from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from .models import PlanItinerary, TravelPlan, TripDay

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
