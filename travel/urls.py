from django.urls import path
from .views import PersonalizePlanView,top_itineraries,all_itineraries_daywise
from . import views
from . import day_planner_views
from . import budget_views

urlpatterns = [
    path("personalize-plan/", PersonalizePlanView.as_view(), name="personalize-plan"),
    path("plans/", views.TravelPlanListView.as_view(), name="plan-list"),
    path("plans/<int:pk>/", views.TravelPlanDetailView.as_view(), name="plan-detail"),
    # path("generate-itinerary/", generate_itinerary, name="generate-itinerary"),
    path('top-itineraries/', top_itineraries, name='top-itineraries'),
    path("nearby-itineraries/", views.nearby_itineraries, name="itineraries-nearby"),
    path("nearby-places/", views.nearby_places, name="nearby-places"),
    path("nearby-place-photo/", views.nearby_place_photo, name="nearby-place-photo"),
    path('route-itineraries/', views.route_itineraries, name='route-itineraries'),  

    path('save-plan-itineraries/', views.save_plan_itineraries, name='save_plan_itineraries'),
    path('allitineraries/', views.all_itineraries_daywise, name='all_itineraries'),
    path('plans/<int:plan_id>/itineraries/add/', views.add_plan_itinerary, name='add_plan_itinerary'),

    # Day-wise Trip Planner
    path('plans/<int:plan_id>/day-planner/', day_planner_views.DayPlannerOverviewView.as_view(), name='day_planner_overview'),
    path('plans/<int:plan_id>/day-planner/items/', day_planner_views.DayPlannerItemCreateView.as_view(), name='day_planner_item_create'),
    path('plans/<int:plan_id>/day-planner/reorder/', day_planner_views.reorder_day_planner_items, name='day_planner_reorder'),
    path('plans/<int:plan_id>/days/', day_planner_views.TripDayListCreateView.as_view(), name='trip_day_list_create'),
    path('plans/<int:plan_id>/days/auto-organize/', day_planner_views.auto_organize_trip_days, name='trip_day_auto_organize'),
    path('days/<int:day_id>/', day_planner_views.TripDayDetailView.as_view(), name='trip_day_detail'),
    path('days/<int:day_id>/activities/', day_planner_views.DayPlannerItemCreateView.as_view(), name='trip_day_activity_create'),
    path('day-planner/items/<int:item_id>/', day_planner_views.DayPlannerItemDetailView.as_view(), name='day_planner_item_detail'),
    path('day-planner/items/<int:item_id>/move/', day_planner_views.move_day_planner_item, name='day_planner_item_move'),

    # Trip Budget & Expense Tracker
    path('plans/<int:plan_id>/budget/', budget_views.TripBudgetOverviewView.as_view(), name='trip_budget_overview'),
    path('plans/<int:plan_id>/budget/summary/', budget_views.TripBudgetSummaryView.as_view(), name='trip_budget_summary'),
    path('plans/<int:plan_id>/budget/categories/', budget_views.TripCategorySummaryView.as_view(), name='trip_budget_categories'),
    path('plans/<int:plan_id>/budget/members/', budget_views.TripMemberSummaryView.as_view(), name='trip_budget_members'),
    path('plans/<int:plan_id>/expenses/', budget_views.TripExpenseListCreateView.as_view(), name='trip_expense_list_create'),
    path('expenses/<int:expense_id>/', budget_views.TripExpenseDetailView.as_view(), name='trip_expense_detail'),

    # Trip Collaboration & Sharing
    path('trips/token/<uuid:token>/', views.get_trip_by_token, name='get_trip_by_token'),
    path('trips/join/<uuid:token>/', views.join_trip, name='join_trip'),
    path('trips/visibility/<int:plan_id>/', views.update_trip_visibility, name='update_trip_visibility'),
    
    # Image Overrides
    path('places/override-image/', views.upload_place_image_override, name='upload_place_image_override'),
    path('itineraries/<int:item_id>/image/', views.update_plan_itinerary_image, name='update_plan_itinerary_image'),
    path('plans/<int:plan_id>/accommodations/', views.AccommodationListCreateView.as_view(), name='accommodation_list_create'),
    path('accommodations/<int:pk>/', views.AccommodationDetailView.as_view(), name='accommodation_detail'),
    
    # Memories
    path('memories/folders/', views.MemoryFolderListCreateView.as_view(), name='memory_folder_list_create'),
    path('memories/folders/<int:pk>/', views.MemoryFolderDetailView.as_view(), name='memory_folder_detail'),
    path('memories/folders/<int:folder_id>/images/', views.MemoryImageListCreateView.as_view(), name='memory_image_list_create'),
    path('memories/images/<int:pk>/', views.MemoryImageDetailView.as_view(), name='memory_image_detail'),
]

