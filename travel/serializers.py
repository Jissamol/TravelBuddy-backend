from rest_framework import serializers
from django.contrib.auth import get_user_model
from .models import (
    TravelPlan,
    TripDay,
    Itinerary,
    PlanItinerary,
    Accommodation,
    MemoryFolder,
    MemoryImage,
    TripBudget,
    TripExpense,
)

User = get_user_model()

class MemoryImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = MemoryImage
        fields = '__all__'
        read_only_fields = ['id', 'uploaded_at', 'folder']

class MemoryFolderSerializer(serializers.ModelSerializer):
    preview_image = serializers.SerializerMethodField()
    images_count = serializers.SerializerMethodField()

    class Meta:
        model = MemoryFolder
        fields = ['id', 'user', 'name', 'description', 'created_at', 'preview_image', 'images_count']
        read_only_fields = ['id', 'created_at', 'user']

    def get_preview_image(self, obj):
        first_image = obj.images.order_by('uploaded_at').first()
        if first_image and first_image.image:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(first_image.image.url)
            return first_image.image.url
        return None

    def get_images_count(self, obj):
        return obj.images.count()

class AccommodationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Accommodation
        fields = '__all__'
        read_only_fields = ['id', 'created_at']

class PlanItinerarySerializer(serializers.ModelSerializer):
    class Meta:
        model = PlanItinerary
        fields = '__all__'
        read_only_fields = ['id', 'created_at', 'updated_at', 'travel_plan', 'trip_day']
        extra_kwargs = {
            'description': {'required': False, 'allow_blank': True, 'default': ''},
            'latitude': {'required': False, 'default': 0.0},
            'longitude': {'required': False, 'default': 0.0},
            'estimated_duration': {'required': False, 'allow_null': True},
        }

    def validate_day_number(self, value):
        if value < 1 or value > 30:
            raise serializers.ValidationError("Day number must be between 1 and 30.")
        return value

    def validate(self, attrs):
        instance = self.instance
        name = attrs.get('name', instance.name if instance else '')
        if isinstance(name, str):
            name = name.strip()
            if 'name' in attrs:
                attrs['name'] = name
        if not name:
            raise serializers.ValidationError({"name": "Activity name cannot be blank."})

        start_time = attrs.get('start_time', instance.start_time if instance else None)
        end_time = attrs.get('end_time', instance.end_time if instance else None)
        if start_time and end_time and end_time < start_time:
            raise serializers.ValidationError({
                "end_time": "End time cannot be earlier than start time."
            })

        if attrs.get('estimated_duration') is None and start_time and end_time:
            start_minutes = start_time.hour * 60 + start_time.minute
            end_minutes = end_time.hour * 60 + end_time.minute
            if end_minutes >= start_minutes and (not instance or 'start_time' in attrs or 'end_time' in attrs):
                attrs['estimated_duration'] = end_minutes - start_minutes

        plan = self.context.get('travel_plan') or (instance.travel_plan if instance else None)
        target_day = attrs.get('day_number', instance.day_number if instance else 1)
        if plan and name:
            dup_qs = PlanItinerary.objects.filter(
                travel_plan=plan,
                day_number=target_day,
                name__iexact=name,
            )
            if instance:
                dup_qs = dup_qs.exclude(pk=instance.pk)
            if dup_qs.exists():
                raise serializers.ValidationError({
                    "name": f"Activity '{name}' already exists on Day {target_day}."
                })

        return attrs

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # Ensure lat/lon mapping for frontend compatibility
        representation['lat'] = representation.get('latitude')
        representation['lon'] = representation.get('longitude')
        representation['image'] = representation.get('custom_image') or representation.get('image_url')
        return representation


class TripDaySerializer(serializers.ModelSerializer):
    activities = serializers.SerializerMethodField()

    class Meta:
        model = TripDay
        fields = [
            'id',
            'travel_plan',
            'day_number',
            'date',
            'description',
            'activities',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'travel_plan', 'created_at', 'updated_at', 'activities']

    def validate_day_number(self, value):
        if value < 1 or value > 30:
            raise serializers.ValidationError("Day number must be between 1 and 30.")
        return value

    def validate(self, attrs):
        plan = self.context.get('travel_plan') or (self.instance.travel_plan if self.instance else None)
        day_number = attrs.get('day_number', self.instance.day_number if self.instance else None)
        if plan and day_number is not None:
            qs = TripDay.objects.filter(travel_plan=plan, day_number=day_number)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({
                    "day_number": f"Day {day_number} already exists for this trip."
                })
        return attrs

    def get_activities(self, obj):
        items = obj.activities.order_by('order_in_day', 'id')
        return PlanItinerarySerializer(items, many=True, context=self.context).data

class TripMemberSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'username', 'email']

class TravelPlanSerializer(serializers.ModelSerializer):
    collaborators_details = TripMemberSerializer(source='collaborators', many=True, read_only=True)
    owner_details = TripMemberSerializer(source='user', read_only=True)
    is_owner = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    
    class Meta:
        model = TravelPlan
        fields = [
            'id', 'user', 'owner_details', 'start_location', 'destination', 'cover_image',
            'total_days', 'created_at', 'updated_at', 'share_token', 'is_public', 
            'collaborators', 'collaborators_details', 'is_owner', 'can_edit'
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'share_token']

    def get_is_owner(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.user == request.user
        return False

    def get_can_edit(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.user == request.user or obj.collaborators.filter(id=request.user.id).exists()
        return False

class ItinerarySerializer(serializers.ModelSerializer):
    """Serializer for Itinerary model with optional distance field"""
    distance = serializers.FloatField(read_only=True, required=False)
    
    class Meta:
        model = Itinerary
        fields = [
            'id',
            'name',
            'description',
            'latitude',
            'longitude',
            'image_url',
            'custom_image',
            'city',
            'distance',
            'created_at'
        ]
        read_only_fields = ['id', 'created_at']

    def to_representation(self, instance):
        """Customize the output representation"""
        representation = super().to_representation(instance)
        
        # Add distance if it exists as an attribute (calculated in view)
        if hasattr(instance, 'distance'):
            representation['distance'] = round(instance.distance, 2)
        
        # Ensure custom_image overrides image_url, then return as 'image' for frontend compatibility
        custom_img = representation.pop('custom_image', None)
        img_url = representation.pop('image_url', None)
        representation['image'] = custom_img or img_url
        
        # Map latitude/longitude to lat/lon for frontend
        representation['lat'] = representation.pop('latitude')
        representation['lon'] = representation.pop('longitude')
        
        return representation


class RouteItinerarySerializer(serializers.Serializer):
    """Serializer for route itinerary responses from external APIs"""
    id = serializers.IntegerField()
    name = serializers.CharField(max_length=255)
    description = serializers.CharField()
    lat = serializers.FloatField()
    lon = serializers.FloatField()
    city = serializers.CharField(max_length=100, required=False, allow_blank=True)
    district = serializers.CharField(max_length=100, required=False, allow_blank=True)
    location = serializers.CharField(max_length=255, required=False, allow_blank=True)
    image = serializers.URLField(required=False, allow_blank=True)
    distance = serializers.FloatField()
    category = serializers.CharField(max_length=100, required=False, allow_blank=True)


class UserTravelPlanListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for listing user's travel plans"""
    duration_days = serializers.SerializerMethodField()
    
    class Meta:
        model = TravelPlan
        fields = [
            'id',
            'start_location',
            'destination',
            'cover_image',
            'total_days',
            'duration_days',
            'is_public',
            'share_token',
            'created_at',
            'updated_at'
        ]
        read_only_fields = ['id', 'created_at']
    
    def get_duration_days(self, obj):
        """Return configured trip duration in days."""
        return obj.total_days


class DayPlanReorderItemSerializer(serializers.Serializer):
    """Single item position update for day-wise reordering."""
    id = serializers.IntegerField()
    day_number = serializers.IntegerField(min_value=1, max_value=30)
    order_in_day = serializers.IntegerField(min_value=0)


class DayPlanReorderSerializer(serializers.Serializer):
    """Bulk reorder payload for moving/reordering items across days."""
    items = DayPlanReorderItemSerializer(many=True)

    def validate_items(self, value):
        seen_ids = set()
        for entry in value:
            item_id = entry['id']
            if item_id in seen_ids:
                raise serializers.ValidationError(f"Duplicate item id {item_id} in reorder payload.")
            seen_ids.add(item_id)
        return value


class MoveDayActivitySerializer(serializers.Serializer):
    """Payload for moving an activity to another day (and optional position)."""
    target_day_number = serializers.IntegerField(min_value=1, max_value=30, required=False)
    target_day_id = serializers.IntegerField(required=False)
    target_order = serializers.IntegerField(min_value=0, required=False)

    def validate(self, attrs):
        if attrs.get('target_day_number') is None and attrs.get('target_day_id') is None:
            raise serializers.ValidationError(
                "Either target_day_number or target_day_id is required."
            )
        return attrs


class TripBudgetSerializer(serializers.ModelSerializer):
    """Serializer for overall trip budget & currency configuration."""

    updated_by_username = serializers.CharField(
        source='updated_by.username', read_only=True
    )

    class Meta:
        model = TripBudget
        fields = [
            'id',
            'travel_plan',
            'total_budget',
            'currency',
            'notes',
            'updated_by',
            'updated_by_username',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'travel_plan', 'updated_by', 'created_at', 'updated_at']

    def validate_total_budget(self, value):
        if value < 0:
            raise serializers.ValidationError("Total budget cannot be negative.")
        return value

    def validate_currency(self, value):
        code = (value or 'USD').strip().upper()
        valid_codes = {choice[0] for choice in TripBudget.CURRENCY_CHOICES}
        if code not in valid_codes:
            raise serializers.ValidationError(
                f"Unsupported currency '{code}'. Choose from: {', '.join(sorted(valid_codes))}."
            )
        return code


class TripExpenseSerializer(serializers.ModelSerializer):
    """Serializer for individual expenses recorded under a TravelPlan."""

    created_by_details = TripMemberSerializer(source='created_by', read_only=True)
    paid_by_details = TripMemberSerializer(source='paid_by', read_only=True)
    day_number = serializers.IntegerField(source='trip_day.day_number', read_only=True)
    category_label = serializers.CharField(
        source='get_category_display', read_only=True
    )

    class Meta:
        model = TripExpense
        fields = [
            'id',
            'travel_plan',
            'trip_day',
            'day_number',
            'created_by',
            'created_by_details',
            'paid_by',
            'paid_by_details',
            'title',
            'description',
            'amount',
            'currency',
            'category',
            'category_label',
            'expense_date',
            'receipt_image',
            'notes',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'travel_plan', 'created_by', 'created_at', 'updated_at']
        extra_kwargs = {
            'description': {'required': False, 'allow_blank': True, 'default': ''},
            'currency': {'required': False},
            'notes': {'required': False, 'allow_blank': True, 'default': ''},
            'expense_date': {'required': False, 'allow_null': True},
            'trip_day': {'required': False, 'allow_null': True},
            'paid_by': {'required': False, 'allow_null': True},
            'receipt_image': {'required': False, 'allow_null': True},
        }

    def validate_title(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            raise serializers.ValidationError("Expense title cannot be blank.")
        return cleaned

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Expense amount must be greater than 0.")
        return value

    def validate_currency(self, value):
        code = (value or 'USD').strip().upper()
        valid_codes = {choice[0] for choice in TripBudget.CURRENCY_CHOICES}
        if code not in valid_codes:
            raise serializers.ValidationError(
                f"Unsupported currency '{code}'. Choose from: {', '.join(sorted(valid_codes))}."
            )
        return code

    def validate_category(self, value):
        normalized = (value or 'other').strip().lower()
        if normalized == 'transport':
            normalized = 'transportation'
        valid_categories = {choice[0] for choice in TripExpense.CATEGORY_CHOICES}
        if normalized not in valid_categories:
            raise serializers.ValidationError(
                f"Invalid category '{value}'. Choose from: {', '.join(sorted(valid_categories))}."
            )
        return normalized

    def validate(self, attrs):
        plan = self.context.get('travel_plan') or (
            self.instance.travel_plan if self.instance else None
        )
        trip_day = attrs.get('trip_day')
        if trip_day is not None and plan and trip_day.travel_plan_id != plan.id:
            raise serializers.ValidationError({
                'trip_day': "Selected trip day does not belong to this travel plan."
            })

        paid_by = attrs.get('paid_by')
        if paid_by is not None and plan:
            is_member = (
                (plan.user_id == paid_by.id)
                or plan.collaborators.filter(id=paid_by.id).exists()
            )
            if not is_member:
                raise serializers.ValidationError({
                    'paid_by': "Payer must be the trip owner or an authorized collaborator."
                })

        return attrs
