from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from .models import PlanItinerary, TravelPlan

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

    def test_owner_and_collaborator_can_read_and_create(self):
        self.client.force_authenticate(user=self.collaborator)
        res = self.client.get(f"/api/travel/plans/{self.plan.id}/day-planner/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.json()
        self.assertEqual(data["totalDays"], 3)
        self.assertEqual(len(data["days"]), 3)
        self.assertTrue(data["plan"]["canEdit"])
        self.assertFalse(data["plan"]["isOwner"])

        create_res = self.client.post(
            f"/api/travel/plans/{self.plan.id}/day-planner/items/",
            {
                "name": "Echo Point",
                "dayNumber": 3,
                "activityType": "sightseeing",
                "location": "Munnar",
                "latitude": 10.123,
                "longitude": 77.123,
                "startTime": "10:00",
                "endTime": "11:30",
            },
            format="json",
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(create_res.json()["dayNumber"], 3)

    def test_stranger_cannot_access_private_or_modify(self):
        self.client.force_authenticate(user=self.stranger)
        read_res = self.client.get(f"/api/travel/plans/{self.plan.id}/day-planner/")
        self.assertEqual(read_res.status_code, status.HTTP_403_FORBIDDEN)

        # Even if trip becomes public, stranger has read-only access
        self.plan.is_public = True
        self.plan.save()
        public_res = self.client.get(f"/api/travel/plans/{self.plan.id}/day-planner/")
        self.assertEqual(public_res.status_code, status.HTTP_200_OK)
        self.assertFalse(public_res.json()["plan"]["canEdit"])

        write_res = self.client.post(
            f"/api/travel/plans/{self.plan.id}/day-planner/items/",
            {"name": "Unauthorized Stop", "dayNumber": 1},
            format="json",
        )
        self.assertEqual(write_res.status_code, status.HTTP_403_FORBIDDEN)

    def test_reorder_and_shrink_days(self):
        self.client.force_authenticate(user=self.owner)
        # Move item2 to day 1 before item1
        reorder_res = self.client.post(
            f"/api/travel/plans/{self.plan.id}/day-planner/reorder/",
            {
                "items": [
                    {"id": self.item2.id, "dayNumber": 1, "orderInDay": 0},
                    {"id": self.item1.id, "dayNumber": 1, "orderInDay": 1},
                ]
            },
            format="json",
        )
        self.assertEqual(reorder_res.status_code, status.HTTP_200_OK)
        day1_items = reorder_res.json()["days"][0]["items"]
        self.assertEqual([i["id"] for i in day1_items], [self.item2.id, self.item1.id])

        # Move item1 to day 3, then shrink total_days to 2 -> item1 moves to day 2
        patch_res = self.client.patch(
            f"/api/travel/day-planner/items/{self.item1.id}/",
            {"dayNumber": 3},
            format="json",
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)

        shrink_res = self.client.patch(
            f"/api/travel/plans/{self.plan.id}/days/",
            {"totalDays": 2},
            format="json",
        )
        self.assertEqual(shrink_res.status_code, status.HTTP_200_OK)
        self.assertEqual(shrink_res.json()["totalDays"], 2)
        day2_items = shrink_res.json()["days"][1]["items"]
        self.assertEqual([i["id"] for i in day2_items], [self.item1.id])

    def test_include_collaborated_plans_filter(self):
        self.client.force_authenticate(user=self.collaborator)
        default_res = self.client.get("/api/travel/plans/")
        self.assertEqual(default_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(default_res.json()), 0)

        collab_res = self.client.get("/api/travel/plans/?include_collaborated=true")
        self.assertEqual(collab_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(collab_res.json()), 1)
        self.assertEqual(collab_res.json()[0]["id"], self.plan.id)
