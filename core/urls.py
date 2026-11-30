from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .auth_views import (
    current_user_view,
    list_users_view,
    list_salesmen_view,
    login_view,
    logout_view,
    register_view,
    user_detail_view,
)
from .project_version_views import (
    project_version_detail_view,
    project_version_original_preview_view,
    project_versions_view,
    restore_project_version_view,
)
from .share_views import (
    folder_share_links_view,
    project_share_links_view,
    resolve_share_link_view,
    revoke_project_share_link_view,
)
from .views import (
    ProjectViewSet,
    ProjectFolderViewSet,
    WallViewSet,
    RoomViewSet,
    CeilingPanelViewSet,
    CeilingPlanViewSet,
    FloorPanelViewSet,
    FloorPlanViewSet,
    DoorViewSet,
    WindowViewSet,
    WallWindowViewSet,
    IntersectionViewSet,
    CeilingZoneViewSet,
    StoreyViewSet,
    PlanAnnotationViewSet,
    WarehouseRackViewSet,
    WarehouseCatalogItemViewSet,
    csrf_token_view,
)

# Create a router for registering viewsets
router = DefaultRouter()
router.register(r'projects', ProjectViewSet, basename='project')
router.register(r'project-folders', ProjectFolderViewSet, basename='project-folder')
router.register(r'walls', WallViewSet, basename='wall')
router.register(r'rooms', RoomViewSet, basename='room')
router.register(r'ceiling-panels', CeilingPanelViewSet, basename='ceiling-panel')  # Endpoint for ceiling panels
router.register(r'ceiling-plans', CeilingPlanViewSet, basename='ceiling-plan')  # Endpoint for ceiling plans
router.register(r'ceiling-zones', CeilingZoneViewSet, basename='ceiling-zone')  # Endpoint for merged ceiling zones
router.register(r'floor-panels', FloorPanelViewSet, basename='floor-panel')  # Endpoint for floor panels
router.register(r'floor-plans', FloorPlanViewSet, basename='floor-plan')  # Endpoint for floor plans
router.register(r'doors', DoorViewSet, basename='door')  # New endpoint for doors
router.register(r'windows', WindowViewSet, basename='window')  # New endpoint for windows on doors
router.register(r'wall-windows', WallWindowViewSet, basename='wall-window')  # New endpoint for windows on walls
router.register(r'intersections', IntersectionViewSet, basename='intersection')  # New endpoint for intersections
router.register(r'storeys', StoreyViewSet, basename='storey')
router.register(r'plan-annotations', PlanAnnotationViewSet, basename='plan-annotation')
router.register(r'warehouse-racks', WarehouseRackViewSet, basename='warehouse-rack')
router.register(r'warehouse-catalog', WarehouseCatalogItemViewSet, basename='warehouse-catalog')

# Define urlpatterns
urlpatterns = [
    path('csrf-token/', csrf_token_view, name='csrf-token'),
    path('auth/me/', current_user_view, name='auth-me'),
    path('auth/login/', login_view, name='auth-login'),
    path('auth/logout/', logout_view, name='auth-logout'),
    path('auth/register/', register_view, name='auth-register'),
    path('auth/users/', list_users_view, name='auth-users-list'),
    path('auth/salesmen/', list_salesmen_view, name='auth-salesmen-list'),
    path('auth/users/<int:user_id>/', user_detail_view, name='auth-user-detail'),
    path('projects/<int:project_id>/versions/', project_versions_view, name='project-versions'),
    path(
        'projects/<int:project_id>/versions/original/',
        project_version_original_preview_view,
        name='project-version-original',
    ),
    path(
        'projects/<int:project_id>/versions/<int:version_id>/',
        project_version_detail_view,
        name='project-version-detail',
    ),
    path(
        'projects/<int:project_id>/versions/<int:version_id>/restore/',
        restore_project_version_view,
        name='project-version-restore',
    ),
    path('projects/<int:project_id>/share-links/', project_share_links_view, name='project-share-links'),
    path(
        'projects/<int:project_id>/share-links/<int:link_id>/revoke/',
        revoke_project_share_link_view,
        name='project-share-link-revoke',
    ),
    path(
        'project-folders/<int:folder_id>/share-links/',
        folder_share_links_view,
        name='folder-share-links',
    ),
    path('share/<str:token>/', resolve_share_link_view, name='share-resolve'),
    path('', include(router.urls)),  # Include all routes defined by the router
]
