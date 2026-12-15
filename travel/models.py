from django.db import models
from django.db.models import Q
from django.conf import settings
from django.core.exceptions import ValidationError

import uuid

class TravelPlan(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, 
        on_delete=models.CASCADE,
        related_name="travel_plans",
        null=True,
        blank=True
    )
    start_location = models.CharField(max_length=255)
    destination = models.CharField(max_length=255)
    cover_image = models.ImageField(upload_to='trip_covers/', null=True, blank=True)
    total_days = models.PositiveIntegerField(default=3)

    
    # Social Features
    share_token = models.UUIDField(default=uuid.uuid4, editable=False, null=True)
    is_public = models.BooleanField(default=False)
    collaborators = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="collaborated_trips",
        blank=True
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.start_location} → {self.destination}"

    class Meta:
        ordering = ['-created_at']


class Itinerary(models.Model):
    name = models.CharField(max_length=255)
    description = models.TextField()
    latitude = models.FloatField()
    longitude = models.FloatField()
    image_url = models.URLField(max_length=500, blank=True)
    custom_image = models.ImageField(upload_to='itinerary_images/', null=True, blank=True)
    city = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['name']
        verbose_name_plural = "Itineraries"



class TripDay(models.Model):
    """Represents a single day within a TravelPlan."""
    travel_plan = models.ForeignKey(
        TravelPlan,
        on_delete=models.CASCADE,
        related_name='trip_days',
    )
    day_number = models.PositiveIntegerField()
    date = models.DateField(null=True, blank=True)
    description = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Day {self.day_number} - {self.travel_plan}"

    class Meta:
        ordering = ['travel_plan', 'day_number']
        constraints = [
            models.UniqueConstraint(
                fields=['travel_plan', 'day_number'],
                name='unique_trip_day_per_plan',
            ),
            models.CheckConstraint(
                condition=Q(day_number__gte=1),
                name='tripday_day_number_gte_1',
            ),
        ]


# NEW MODEL: Store places for each travel plan
class PlanItinerary(models.Model):
    """Links places to specific travel plans with day organization"""
    travel_plan = models.ForeignKey(
        TravelPlan,
        on_delete=models.CASCADE,
        related_name='plan_itineraries'
    )
    trip_day = models.ForeignKey(
        TripDay,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='activities',
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    latitude = models.FloatField(default=0.0)
    longitude = models.FloatField(default=0.0)
    image_url = models.URLField(max_length=500, blank=True)
    custom_image = models.ImageField(upload_to='itinerary_images/', null=True, blank=True)
    city = models.CharField(max_length=100, blank=True)
    location = models.CharField(max_length=255, blank=True)
    distance = models.FloatField(default=0)  # Distance from start
    category = models.CharField(max_length=100, blank=True)
    day_number = models.IntegerField(default=1)  # Which day of the trip
    order_in_day = models.IntegerField(default=0)  # Order within that day
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    estimated_duration = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Estimated duration in minutes",
    )
    activity_type = models.CharField(max_length=50, default='sightseeing') # sightseeing, transport, food, accommodation
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        if self.day_number is not None and self.day_number < 1:
            raise ValidationError({"day_number": "Day number must be at least 1."})
        if self.order_in_day is not None and self.order_in_day < 0:
            raise ValidationError({"order_in_day": "Order in day cannot be negative."})
        if self.start_time and self.end_time and self.end_time < self.start_time:
            raise ValidationError({"end_time": "End time cannot be earlier than start time."})

    def save(self, *args, **kwargs):
        if self.day_number is None or self.day_number < 1:
            self.day_number = 1
        if self.order_in_day is None or self.order_in_day < 0:
            self.order_in_day = 0

        if self.travel_plan_id:
            if not self.trip_day_id or (self.trip_day and self.trip_day.day_number != self.day_number):
                trip_day, _ = TripDay.objects.get_or_create(
                    travel_plan_id=self.travel_plan_id,
                    day_number=self.day_number,
                )
                self.trip_day = trip_day

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} - Day {self.day_number} ({self.travel_plan})"

    class Meta:
        ordering = ['travel_plan', 'day_number', 'order_in_day']
        verbose_name_plural = "Plan Itineraries"
        constraints = [
            models.CheckConstraint(
                condition=Q(day_number__gte=1),
                name='planitinerary_day_number_gte_1',
            ),
            models.CheckConstraint(
                condition=Q(order_in_day__gte=0),
                name='planitinerary_order_in_day_gte_0',
            ),
        ]


class PlaceImageOverride(models.Model):
    """Stores global user-uploaded image overrides for Google Places/OSM places."""
    place_id = models.CharField(max_length=255, unique=True, db_index=True)
    image = models.ImageField(upload_to='place_overrides/')
    created_at = models.DateTimeField(auto_now_add=True)
    
    def __str__(self):
        return f"Override for {self.place_id}"

class Accommodation(models.Model):
    travel_plan = models.ForeignKey(
        TravelPlan,
        on_delete=models.CASCADE,
        related_name='accommodations'
    )
    hotel_name = models.CharField(max_length=255)
    address = models.TextField(blank=True)
    check_in = models.DateTimeField()
    check_out = models.DateTimeField()
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    booking_reference = models.CharField(max_length=100, blank=True)
    contact_number = models.CharField(max_length=50, blank=True)
    notes = models.TextField(blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    def __str__(self):
        return f"{self.hotel_name} for {self.travel_plan}"

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        super().save(*args, **kwargs)
        
        # Automatically insert into itinerary if it's new
        if is_new:
            # We can calculate day_number based on check_in compared to travel_plan created_at or just put it on Day 1
            # Assuming travel plan starts around check_in date or just insert it and let user reorder
            PlanItinerary.objects.create(
                travel_plan=self.travel_plan,
                name=self.hotel_name,
                description=f"Check-in at {self.hotel_name}. Ref: {self.booking_reference}. Notes: {self.notes}",
                location=self.address,
                latitude=0.0, # Could be updated via geocoding
                longitude=0.0,
                day_number=1, # Default to day 1, users can change
                order_in_day=99, # Put at the end of the day by default
                start_time=self.check_in.time(),
                end_time=self.check_out.time(),
                activity_type='accommodation'
            )

class MemoryFolder(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_folders",
        null=True,
        blank=True
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.user.username})"
        
class MemoryImage(models.Model):
    folder = models.ForeignKey(
        MemoryFolder,
        on_delete=models.CASCADE,
        related_name="images"
    )
    image = models.ImageField(upload_to='memories/')
    caption = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Image in {self.folder.name}"


class TripBudget(models.Model):
    """Stores overall budget and currency configuration for a TravelPlan."""

    CURRENCY_CHOICES = [
        ('USD', 'US Dollar ($)'),
        ('EUR', 'Euro (€)'),
        ('GBP', 'British Pound (£)'),
        ('INR', 'Indian Rupee (₹)'),
        ('JPY', 'Japanese Yen (¥)'),
        ('AUD', 'Australian Dollar (A$)'),
        ('CAD', 'Canadian Dollar (C$)'),
        ('SGD', 'Singapore Dollar (S$)'),
        ('AED', 'UAE Dirham (AED)'),
    ]

    travel_plan = models.OneToOneField(
        TravelPlan,
        on_delete=models.CASCADE,
        related_name='budget',
    )
    total_budget = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=10, choices=CURRENCY_CHOICES, default='USD')
    notes = models.TextField(blank=True, default='')
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_budgets',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.travel_plan} Budget: {self.currency} {self.total_budget}"

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(total_budget__gte=0),
                name='tripbudget_total_budget_gte_0',
            ),
        ]


class TripExpense(models.Model):
    """Individual expense recorded under a TravelPlan."""

    CATEGORY_CHOICES = [
        ('accommodation', 'Accommodation'),
        ('food', 'Food & Dining'),
        ('transportation', 'Transportation'),
        ('flights', 'Flights'),
        ('activities', 'Activities & Entertainment'),
        ('shopping', 'Shopping'),
        ('tickets', 'Tickets & Entry Fees'),
        ('other', 'Other'),
    ]

    travel_plan = models.ForeignKey(
        TravelPlan,
        on_delete=models.CASCADE,
        related_name='expenses',
    )
    trip_day = models.ForeignKey(
        TripDay,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_expenses',
    )
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='paid_expenses',
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(
        max_length=10,
        choices=TripBudget.CURRENCY_CHOICES,
        default='USD',
    )
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES, default='other')
    expense_date = models.DateField(null=True, blank=True)
    receipt_image = models.ImageField(
        upload_to='expense_receipts/', null=True, blank=True
    )
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.title} ({self.currency} {self.amount}) - {self.travel_plan}"

    class Meta:
        ordering = ['expense_date', 'created_at', 'id']
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='tripexpense_amount_gt_0',
            ),
        ]
