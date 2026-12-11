import hmac
import logging
import os

from django.db.models import Q, Max
from django.middleware.csrf import get_token
from rest_framework import serializers, viewsets, status
from rest_framework.response import Response
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny
from .models import Project, ProjectFolder, ProjectComment, PlanAnnotation, Storey, Wall, Room, CeilingPanel, CeilingPlan, FloorPanel, FloorPlan, Door, Window, WallWindow, Intersection, CeilingZone, WarehouseRack, WarehouseCatalogItem
from .serializers import (
    ProjectSerializer, ProjectListSerializer, ProjectRetrieveSerializer, ProjectFolderSerializer, StoreySerializer, WallSerializer, RoomSerializer, RoomLayoutSerializer,
    CeilingPanelSerializer, CeilingPlanSerializer, FloorPanelSerializer, FloorPlanSerializer,
    DoorSerializer, WindowSerializer, WallWindowSerializer, IntersectionSerializer, CeilingZoneSerializer,
    ProjectCommentSerializer, PlanAnnotationSerializer, WarehouseRackSerializer, WarehouseCatalogItemSerializer,
)
from .comment_utils import get_unread_comment_counts, mark_project_comments_read
from django.contrib.auth.models import User
from .permissions import CanAddProjectComment, PlanAnnotationPermission
from .project_visibility import scope_queryset_for_salesman
from .role_utils import ROLE_SALESMAN, user_can_edit
from .services import WallService, RoomService, DoorService, CeilingService, FloorService, normalize_wall_coordinates
from .warehouse_arrange import arrange_warehouse, layout_racks, rack_places
from .warehouse_import import parse_stock_file, placement_note
from .share_utils import scope_queryset_for_anonymous_share


logger = logging.getLogger(__name__)


class ShareScopedModelViewSet(viewsets.ModelViewSet):
    """ModelViewSet that scopes anonymous share sessions to one project."""

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        queryset = scope_queryset_for_anonymous_share(self.request, queryset)
        return scope_queryset_for_salesman(self.request, queryset)


class ProjectViewSet(ShareScopedModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer

    def get_queryset(self):
        # Keep list endpoint lean for fast homepage loads.
        if self.action == 'list':
            queryset = (
                Project.objects
                .filter(hidden_from_list=False)
                .select_related('folder', 'created_by', 'last_edited_by')
                .only(
                    'id',
                    'name',
                    'width',
                    'length',
                    'height',
                    'wall_thickness',
                    'folder_id',
                    'list_order',
                    'hidden_from_list',
                    'created_by_id',
                    'last_edited_by_id',
                    'created_at',
                    'updated_at',
                    'folder__id',
                    'folder__name',
                    'created_by__username',
                    'last_edited_by__username',
                )
                .order_by('folder__order', 'list_order', '-updated_at', '-id')
            )
            if user_can_edit(self.request.user):
                queryset = queryset.prefetch_related('visible_to_salesmen')
            return queryset
        if self.action == 'retrieve':
            return (
                Project.objects
                .prefetch_related('storeys', 'rooms', 'rooms__storey')
            )
        return super().get_queryset()

    def get_serializer_class(self):
        if self.action == 'list':
            return ProjectListSerializer
        if self.action == 'retrieve':
            return ProjectRetrieveSerializer
        return ProjectSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action == 'list':
            queryset = self.filter_queryset(self.get_queryset())
            project_ids = list(queryset.values_list('id', flat=True))
            context['unread_comment_counts'] = get_unread_comment_counts(
                self.request.user,
                project_ids,
            )
        elif self.action == 'retrieve':
            pk = self.kwargs.get(self.lookup_field)
            if pk is not None:
                context['unread_comment_counts'] = get_unread_comment_counts(
                    self.request.user,
                    [int(pk)],
                )
        return context

    def _acting_user(self):
        user = self.request.user
        return user if user.is_authenticated else None

    def _refresh_project_for_list(self, project):
        return (
            Project.objects
            .select_related('folder', 'created_by', 'last_edited_by')
            .prefetch_related('visible_to_salesmen')
            .get(pk=project.pk)
        )

    def _list_project_response(self, project, status_code=status.HTTP_200_OK):
        refreshed = self._refresh_project_for_list(project)
        return Response(
            ProjectListSerializer(refreshed, context={'request': self.request}).data,
            status=status_code,
        )

    def perform_create(self, serializer):
        user = self._acting_user()
        serializer.save(created_by=user, last_edited_by=user)

    def perform_update(self, serializer):
        serializer.save(last_edited_by=self._acting_user())

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return self._list_project_response(serializer.instance)

    def partial_update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return self.update(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user if request.user.is_authenticated else None
        project = serializer.save(created_by=user, last_edited_by=user)

        # Create default walls using the service
        # Ensure a default ground-floor storey exists
        default_storey, _ = Storey.objects.get_or_create(
            project=project,
            order=0,
            defaults={
                'name': 'Ground Floor',
                'elevation_mm': 0.0,
                'default_room_height_mm': project.height if project.height else 3000.0,
            },
        )

        WallService.create_default_walls(project, storey=default_storey)
        from .project_versions import ensure_project_baseline
        ensure_project_baseline(project)
        return self._list_project_response(project, status.HTTP_201_CREATED)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        from .project_versions import prepare_project_original_on_open
        show_original = str(request.query_params.get('original', '')).lower() in ('1', 'true', 'yes')
        if show_original:
            instance = prepare_project_original_on_open(instance, user=request.user)
            instance = Project.objects.get(pk=instance.pk)
        elif user_can_edit(request.user):
            from .project_versions import ensure_project_baseline
            instance = ensure_project_baseline(instance)
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='import-from-pdf')
    def import_from_pdf(self, request):
        """
        Create a new project from a DWG or DXF floor plan.

        multipart:
          - name: required project name (user-entered)
          - file: DWG or DXF
          - region_index: optional plan cluster
        """
        if not user_can_edit(request.user):
            return Response({'error': 'Edit permission required.'}, status=status.HTTP_403_FORBIDDEN)

        name = (request.data.get('name') or '').strip()
        if not name:
            return Response({'error': 'Project name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        upload = request.FILES.get('file')
        if not upload:
            return Response({'error': 'Plan file is required (field name: file).'}, status=status.HTTP_400_BAD_REQUEST)

        filename = (upload.name or '').lower()
        if filename.endswith('.pdf'):
            return Response(
                {'error': 'PDF import is not supported. Use a DWG or DXF file.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not filename.endswith(('.dwg', '.dxf')):
            return Response(
                {'error': 'Supported file types: DWG, DXF.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            page_index = int(request.data.get('page_index', 0))
        except (TypeError, ValueError):
            return Response({'error': 'page_index must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            region_index = int(request.data.get('region_index', 0))
        except (TypeError, ValueError):
            return Response({'error': 'region_index must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from .dwg_plan_import import extract_plan_from_upload_bytes
            from .pdf_plan_import import persist_plan_import
            preview = extract_plan_from_upload_bytes(
                upload.read(),
                filename=filename,
                page_index=page_index,
                region_index=region_index,
            )
        except RuntimeError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            logger.exception('Plan create-from-import failed')
            return Response({'error': f'Failed to parse plan file: {exc}'}, status=status.HTTP_400_BAD_REQUEST)

        walls_data = preview.get('walls') or []
        if not walls_data:
            return Response({'error': 'No walls found in the plan file.'}, status=status.HTTP_400_BAD_REQUEST)

        meta = preview.get('project_meta') or {}
        max_x = max(max(w['start_x'], w['end_x']) for w in walls_data)
        max_y = max(max(w['start_y'], w['end_y']) for w in walls_data)
        width = float(meta.get('width') or preview.get('overall_width_mm') or max_x or 1000)
        length = float(meta.get('length') or max_y or 1000)
        height = float(meta.get('height') or preview.get('height_mm') or 2500)
        thickness = float(meta.get('wall_thickness') or preview.get('thickness_mm') or 100)

        serializer = self.get_serializer(data={
            'name': name,
            'width': max(width, 100),
            'length': max(length, 100),
            'height': max(height, 100),
            'wall_thickness': max(thickness, 25),
        })
        serializer.is_valid(raise_exception=True)
        user = request.user if request.user.is_authenticated else None
        project = serializer.save(created_by=user, last_edited_by=user)

        default_storey, _ = Storey.objects.get_or_create(
            project=project,
            order=0,
            defaults={
                'name': 'Ground Floor',
                'elevation_mm': 0.0,
                'default_room_height_mm': project.height if project.height else 3000.0,
            },
        )

        # Replace auto boundary walls with full PDF plan entities
        Wall.objects.filter(project=project).delete()
        created = persist_plan_import(
            project=project,
            storey=default_storey,
            preview=preview,
            replace_existing=False,
        )

        refreshed = self._refresh_project_for_list(project)
        payload = ProjectListSerializer(refreshed).data
        payload['import_meta'] = {
            'created_count': len(created['walls']),
            'doors_count': len(created['doors']),
            'rooms_count': len(created['rooms']),
            'intersections_count': len(created['intersections']),
            'dialect': preview.get('dialect'),
            'cluster': preview.get('cluster'),
            'regions': preview.get('regions'),
            'region_index': preview.get('region_index'),
            'dimensions': preview.get('dimensions'),
            'panel_hints': preview.get('panel_hints'),
            'notes': preview.get('notes'),
        }
        return Response(payload, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def walls(self, request, pk=None):
        """Retrieve walls associated with a specific project"""
        project = self.get_object()
        walls = (
            Wall.objects
            .filter(project_id=project.pk)
            .prefetch_related('windows', 'rooms')
        )
        serializer = WallSerializer(walls, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='open-layout')
    def open_layout(self, request, pk=None):
        """One payload for opening a project: layout only, no ceiling/floor panels."""
        project = self.get_object()
        show_original = str(request.query_params.get('original', '')).lower() in ('1', 'true', 'yes')
        if show_original:
            from .project_versions import prepare_project_original_on_open
            project = prepare_project_original_on_open(project, user=request.user)
        elif user_can_edit(request.user):
            from .project_versions import ensure_project_baseline
            project = ensure_project_baseline(project)

        project = (
            Project.objects
            .prefetch_related('storeys', 'rooms', 'rooms__storey', 'rooms__walls')
            .get(pk=project.pk)
        )
        walls = (
            Wall.objects
            .filter(project_id=project.pk)
            .prefetch_related('windows', 'rooms')
        )
        doors = Door.objects.filter(project_id=project.pk).prefetch_related('windows')
        intersections = Intersection.objects.filter(project_id=project.pk)
        annotations = (
            PlanAnnotation.objects
            .filter(project_id=project.pk)
            .select_related('created_by')
        )
        context = self.get_serializer_context()
        context['unread_comment_counts'] = get_unread_comment_counts(request.user, [project.pk])
        return Response({
            'project': ProjectRetrieveSerializer(project, context=context).data,
            'walls': WallSerializer(walls, many=True).data,
            'doors': DoorSerializer(doors, many=True).data,
            'rooms': RoomLayoutSerializer(project.rooms.all(), many=True).data,
            'intersections': IntersectionSerializer(intersections, many=True).data,
            'storeys': StoreySerializer(project.storeys.all(), many=True).data,
            'plan_annotations': PlanAnnotationSerializer(annotations, many=True).data,
        })

    @action(
        detail=True,
        methods=['post'],
        url_path='import-pdf-walls',
    )
    def import_pdf_walls(self, request, pk=None):
        """
        Preview or import a United Panel plan from DWG / DXF
        (walls and joints when detected).

        multipart form:
          - file: DWG or DXF
          - confirm: 'true' to persist (default preview only)
          - storey: optional storey id
          - replace_existing: 'true' to delete existing walls/doors/rooms/joints first
          - region_index: optional plan cluster (default 0 = largest)
        """
        if not user_can_edit(request.user):
            return Response({'error': 'Edit permission required.'}, status=status.HTTP_403_FORBIDDEN)

        project = self.get_object()
        upload = request.FILES.get('file')
        if not upload:
            return Response({'error': 'Plan file is required (field name: file).'}, status=status.HTTP_400_BAD_REQUEST)

        filename = (upload.name or '').lower()
        if filename.endswith('.pdf'):
            return Response(
                {'error': 'PDF import is not supported. Use a DWG or DXF file.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not filename.endswith(('.dwg', '.dxf')):
            return Response(
                {'error': 'Supported file types: DWG, DXF.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            page_index = int(request.data.get('page_index', 0))
        except (TypeError, ValueError):
            return Response({'error': 'page_index must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            region_index = int(request.data.get('region_index', 0))
        except (TypeError, ValueError):
            return Response({'error': 'region_index must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)

        confirm = str(request.data.get('confirm', 'false')).lower() in ('1', 'true', 'yes')
        replace_existing = str(request.data.get('replace_existing', 'false')).lower() in ('1', 'true', 'yes')

        try:
            from .dwg_plan_import import extract_plan_from_upload_bytes
            from .pdf_plan_import import persist_plan_import
            preview = extract_plan_from_upload_bytes(
                upload.read(),
                filename=filename,
                page_index=page_index,
                region_index=region_index,
            )
        except RuntimeError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            logger.exception('Plan wall import failed')
            return Response({'error': f'Failed to parse plan file: {exc}'}, status=status.HTTP_400_BAD_REQUEST)

        if not confirm:
            return Response({'preview': True, **preview}, status=status.HTTP_200_OK)

        storey = None
        storey_id = request.data.get('storey')
        if storey_id not in (None, ''):
            try:
                storey = Storey.objects.get(id=int(storey_id), project=project)
            except (TypeError, ValueError, Storey.DoesNotExist):
                return Response({'error': 'Invalid storey for this project.'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            storey = project.storeys.order_by('id').first()

        height = float(preview.get('height_mm') or project.height or 2500)
        thickness = float(preview.get('thickness_mm') or project.wall_thickness or 100)

        created = persist_plan_import(
            project=project,
            storey=storey,
            preview=preview,
            replace_existing=replace_existing,
        )

        if replace_existing and created['walls']:
            max_x = max(max(w.start_x, w.end_x) for w in created['walls'])
            max_y = max(max(w.start_y, w.end_y) for w in created['walls'])
            project.width = max(float(preview.get('overall_width_mm') or max_x), 100)
            project.length = max(float(max_y), 100)
            project.height = height
            project.wall_thickness = thickness
            project.save(update_fields=['width', 'length', 'height', 'wall_thickness'])

        return Response(
            {
                'preview': False,
                'created_count': len(created['walls']),
                'walls': WallSerializer(created['walls'], many=True).data,
                'doors': DoorSerializer(created['doors'], many=True).data,
                'rooms': RoomSerializer(created['rooms'], many=True).data,
                'intersections': IntersectionSerializer(created['intersections'], many=True).data,
                'import_meta': {
                    'dialect': preview.get('dialect'),
                    'cluster': preview.get('cluster'),
                    'regions': preview.get('regions'),
                    'region_index': preview.get('region_index'),
                    'scale_mm_per_pt': preview.get('scale_mm_per_pt'),
                    'overall_width_mm': preview.get('overall_width_mm'),
                    'height_mm': height,
                    'thickness_mm': thickness,
                    'dimensions': preview.get('dimensions'),
                    'panel_hints': preview.get('panel_hints'),
                    'doors_count': len(created['doors']),
                    'rooms_count': len(created['rooms']),
                    'intersections_count': len(created['intersections']),
                    'notes': preview.get('notes'),
                },
            },
            status=status.HTTP_201_CREATED,
        )

    @action(
        detail=True,
        methods=['get', 'post'],
        url_path='comments',
        permission_classes=[CanAddProjectComment],
    )
    def comments(self, request, pk=None):
        project = self.get_object()

        if request.method == 'GET':
            if not request.user.is_authenticated:
                return Response({'error': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)
            comments = (
                ProjectComment.objects
                .filter(project=project)
                .select_related('author', 'resolved_by')
                .order_by('-created_at', '-id')
            )
            serializer = ProjectCommentSerializer(comments, many=True)
            return Response({'comments': serializer.data}, status=status.HTTP_200_OK)

        body = (request.data.get('body') or '').strip()
        if not body:
            return Response({'error': 'Comment text is required.'}, status=status.HTTP_400_BAD_REQUEST)

        raw_wall_ids = request.data.get('wall_ids') or []
        if not isinstance(raw_wall_ids, list):
            return Response({'error': 'wall_ids must be a list of integers.'}, status=status.HTTP_400_BAD_REQUEST)

        wall_ids = []
        for value in raw_wall_ids:
            try:
                wall_ids.append(int(value))
            except (TypeError, ValueError):
                return Response({'error': 'wall_ids must be a list of integers.'}, status=status.HTTP_400_BAD_REQUEST)

        if wall_ids:
            valid_ids = set(
                Wall.objects.filter(project=project, id__in=wall_ids).values_list('id', flat=True)
            )
            invalid = [wall_id for wall_id in wall_ids if wall_id not in valid_ids]
            if invalid:
                return Response(
                    {'error': f'Invalid wall IDs for this project: {invalid}'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            wall_ids = list(dict.fromkeys(wall_ids))

        comment = ProjectComment.objects.create(
            project=project,
            author=request.user,
            body=body,
            wall_ids=wall_ids,
        )
        serializer = ProjectCommentSerializer(comment)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(
        detail=True,
        methods=['patch'],
        url_path=r'comments/(?P<comment_id>\d+)/status',
        permission_classes=[CanAddProjectComment],
    )
    def update_comment_status(self, request, pk=None, comment_id=None):
        if not request.user.is_authenticated:
            return Response({'error': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)
        if not user_can_edit(request.user):
            return Response({'error': 'Only editors can update comment status.'}, status=status.HTTP_403_FORBIDDEN)

        project = self.get_object()
        try:
            comment = ProjectComment.objects.get(project=project, pk=comment_id)
        except ProjectComment.DoesNotExist:
            return Response({'error': 'Comment not found.'}, status=status.HTTP_404_NOT_FOUND)

        new_status = (request.data.get('status') or '').strip().lower()
        valid_statuses = {ProjectComment.STATUS_OPEN, ProjectComment.STATUS_DONE}
        if new_status not in valid_statuses:
            return Response(
                {'error': f'status must be one of: {", ".join(sorted(valid_statuses))}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from django.utils import timezone

        comment.status = new_status
        if new_status == ProjectComment.STATUS_DONE:
            comment.resolved_at = timezone.now()
            comment.resolved_by = request.user
        else:
            comment.resolved_at = None
            comment.resolved_by = None
        comment.save(update_fields=['status', 'resolved_at', 'resolved_by'])

        serializer = ProjectCommentSerializer(comment)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(
        detail=True,
        methods=['post'],
        url_path='comments/mark-read',
        permission_classes=[CanAddProjectComment],
    )
    def mark_comments_read(self, request, pk=None):
        if not request.user.is_authenticated:
            return Response({'error': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)
        if not user_can_edit(request.user):
            return Response({'error': 'Only editors can mark comments as read.'}, status=status.HTTP_403_FORBIDDEN)
        project = self.get_object()
        mark_project_comments_read(request.user, project)
        return Response({'message': 'Comments marked as read.'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['put', 'patch'], url_path='salesman-viewers')
    def salesman_viewers(self, request, pk=None):
        """Set which salesman accounts can see this project."""
        if not user_can_edit(request.user):
            return Response({'error': 'Edit permission required.'}, status=status.HTTP_403_FORBIDDEN)

        project = self.get_object()
        raw_ids = request.data.get('user_ids', request.data.get('visible_to_salesman_ids'))
        if raw_ids is None:
            return Response({'error': 'user_ids is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(raw_ids, list):
            return Response({'error': 'user_ids must be a list of integers.'}, status=status.HTTP_400_BAD_REQUEST)

        user_ids = []
        for value in raw_ids:
            try:
                user_ids.append(int(value))
            except (TypeError, ValueError):
                return Response(
                    {'error': 'user_ids must be a list of integers.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        unique_ids = list(dict.fromkeys(user_ids))
        if unique_ids:
            users = list(
                User.objects.filter(id__in=unique_ids, profile__role=ROLE_SALESMAN)
            )
            found_ids = {user.id for user in users}
            missing = [uid for uid in unique_ids if uid not in found_ids]
            if missing:
                return Response(
                    {'error': f'Not salesman accounts: {missing}'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            users = []

        project.visible_to_salesmen.set(users)
        return self._list_project_response(project)


class ProjectFolderViewSet(ShareScopedModelViewSet):
    queryset = ProjectFolder.objects.all()
    serializer_class = ProjectFolderSerializer

    def get_queryset(self):
        return ProjectFolder.objects.all().order_by('order', 'name', 'id')

    def perform_create(self, serializer):
        parent = serializer.validated_data.get('parent')
        order = serializer.validated_data.get('order')
        if order is None:
            sibling_qs = ProjectFolder.objects.filter(parent=parent)
            existing_max = sibling_qs.aggregate(Max('order'))['order__max']
            order = (existing_max or 0) + 1
        serializer.save(order=order)


class StoreyViewSet(ShareScopedModelViewSet):
    queryset = Storey.objects.all()
    serializer_class = StoreySerializer

    def get_queryset(self):
        project_id = self.request.query_params.get('project')
        if project_id:
            return Storey.objects.filter(project_id=project_id).order_by('order', 'elevation_mm', 'id')
        return super().get_queryset()

    def perform_create(self, serializer):
        project = serializer.validated_data.get('project')
        if project is None:
            project_id = self.request.data.get('project')
            if not project_id:
                raise serializers.ValidationError({'project': 'Project is required'})
            try:
                project = Project.objects.get(pk=project_id)
            except Project.DoesNotExist:
                raise serializers.ValidationError({'project': 'Project not found'})

        order = serializer.validated_data.get('order')
        if order is None:
            existing_max = Storey.objects.filter(project=project).aggregate(Max('order'))['order__max']
            order = (existing_max or 0) + 1
        serializer.save(project=project, order=order)

    def destroy(self, request, *args, **kwargs):
        storey = self.get_object()
        lowest_storey = (
            Storey.objects
            .filter(project=storey.project)
            .order_by('order', 'elevation_mm', 'id')
            .first()
        )
        if lowest_storey and storey.id == lowest_storey.id:
            return Response(
                {'error': 'The ground floor cannot be deleted.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        return super().destroy(request, *args, **kwargs)


@api_view(['GET'])
@permission_classes([AllowAny])
def csrf_token_view(request):
    return Response({'csrfToken': get_token(request)})

class WallViewSet(ShareScopedModelViewSet):
    queryset = Wall.objects.all().prefetch_related('windows')
    serializer_class = WallSerializer

    def get_queryset(self):
        """Optionally filter walls by project ID"""
        project_id = self.request.query_params.get('project')
        if project_id:
            return Wall.objects.filter(project_id=project_id).prefetch_related('windows', 'rooms')
        return super().get_queryset()

    def create(self, request, *args, **kwargs):
        """Create a new wall with normalized coordinates"""
        # Normalize wall coordinates before validation
        data = request.data.copy()
        if 'start_x' in data and 'start_y' in data and 'end_x' in data and 'end_y' in data:
            norm_start_x, norm_start_y, norm_end_x, norm_end_y = normalize_wall_coordinates(
                data['start_x'], data['start_y'], data['end_x'], data['end_y']
            )
            data['start_x'] = norm_start_x
            data['start_y'] = norm_start_y
            data['end_x'] = norm_end_x
            data['end_y'] = norm_end_y

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        wall = serializer.save()
        
        # If user provided base_elevation_mm, mark it as manual and skip auto-update
        # Otherwise, auto-update based on room relationships
        from .services import WallService
        if 'base_elevation_mm' in request.data:
            wall.base_elevation_manual = True
            wall.save(update_fields=['base_elevation_manual'])
        else:
            WallService.update_wall_base_elevations([wall.id])
        
        # Refresh the wall to get updated base_elevation_mm
        wall.refresh_from_db()
        return Response(WallSerializer(wall).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        """Update wall properties"""
        instance = self.get_object()
        data = request.data.copy()
        if all(key in data for key in ('start_x', 'start_y', 'end_x', 'end_y')):
            norm_start_x, norm_start_y, norm_end_x, norm_end_y = normalize_wall_coordinates(
                data['start_x'], data['start_y'], data['end_x'], data['end_y']
            )
            data['start_x'] = norm_start_x
            data['start_y'] = norm_start_y
            data['end_x'] = norm_end_x
            data['end_y'] = norm_end_y
        serializer = self.get_serializer(instance, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        
        # If user provided base_elevation_mm, mark it as manual and skip auto-update
        # Otherwise, auto-update based on room relationships (will respect existing manual flag)
        from .services import WallService
        if 'base_elevation_mm' in request.data:
            instance.base_elevation_manual = True
            instance.save(update_fields=['base_elevation_manual'])
        else:
            WallService.update_wall_base_elevations([instance.id])
        instance.refresh_from_db()
        
        # After updating a wall, recalculate room boundaries ONLY for rooms on the same storey
        # This prevents cross-level contamination when editing walls on different levels
        from .services import RoomService
        rooms_with_wall = instance.rooms.all()
        
        # Filter rooms by the wall's storey to prevent affecting other levels
        if instance.storey_id:
            # Only recalculate rooms on the same storey as the wall
            rooms_to_update = rooms_with_wall.filter(storey_id=instance.storey_id)
        else:
            # If wall has no storey, only update rooms that also have no storey
            # (This handles legacy data or unassigned walls)
            rooms_to_update = rooms_with_wall.filter(storey__isnull=True)
        
        for room in rooms_to_update:
            RoomService.recalculate_room_boundary_from_walls(room.id)
        
        return Response(self.get_serializer(instance).data)

    @action(detail=False, methods=['post'])
    def create_wall(self, request):
        """Create a new wall"""
        project_id = request.data.get('project')
        if not project_id:
            return Response({'error': 'Project ID is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            project = Project.objects.get(pk=project_id)
        except Project.DoesNotExist:
            return Response({'error': 'Project not found'}, status=status.HTTP_404_NOT_FOUND)

        # Normalize wall coordinates before validation
        data = request.data.copy()
        if 'start_x' in data and 'start_y' in data and 'end_x' in data and 'end_y' in data:
            norm_start_x, norm_start_y, norm_end_x, norm_end_y = normalize_wall_coordinates(
                data['start_x'], data['start_y'], data['end_x'], data['end_y']
            )
            data['start_x'] = norm_start_x
            data['start_y'] = norm_start_y
            data['end_x'] = norm_end_x
            data['end_y'] = norm_end_y

        serializer = self.get_serializer(data=data)
        if serializer.is_valid():
            wall = serializer.save(project=project)
            from .services import WallService
            if 'base_elevation_mm' in request.data:
                wall.base_elevation_manual = True
                wall.save(update_fields=['base_elevation_manual'])
            else:
                WallService.update_wall_base_elevations([wall.id])
            wall.refresh_from_db()
            return Response(WallSerializer(wall).data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'])
    def split_wall(self, request):
        """Split a wall at a specific intersection point"""
        wall_id = request.data.get('wall_id')
        intersection_x = request.data.get('intersection_x')
        intersection_y = request.data.get('intersection_y')

        if not all([wall_id, intersection_x, intersection_y]):
            return Response(
                {'error': 'wall_id, intersection_x, and intersection_y are required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            split_wall_1, split_wall_2 = WallService.split_wall(wall_id, intersection_x, intersection_y)
            
            # After splitting a wall, recalculate room boundaries for all rooms that contained the original wall
            from .services import RoomService
            original_wall = Wall.objects.get(pk=wall_id)
            rooms_with_wall = original_wall.rooms.all()
            for room in rooms_with_wall:
                RoomService.recalculate_room_boundary_from_walls(room.id)
            
            return Response(
                {
                    'split_wall_1': WallSerializer(split_wall_1).data,
                    'split_wall_2': WallSerializer(split_wall_2).data,
                },
                status=status.HTTP_201_CREATED,
            )
        except Wall.DoesNotExist:
            return Response({'error': 'Wall not found'}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'])
    def merge_walls(self, request):
        """Merge two walls into one"""
        wall_ids = request.data.get('wall_ids')
        if not wall_ids or len(wall_ids) != 2:
            return Response(
                {'error': 'Exactly two wall_ids are required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            wall_1 = Wall.objects.get(pk=wall_ids[0])
            wall_2 = Wall.objects.get(pk=wall_ids[1])
            
            # Get rooms that contain these walls before merging
            rooms_with_walls = set()
            rooms_with_walls.update(wall_1.rooms.all())
            rooms_with_walls.update(wall_2.rooms.all())
            
            merged_wall = WallService.merge_walls(wall_1, wall_2)
            
            # After merging walls, recalculate room boundaries for all affected rooms
            from .services import RoomService
            for room in rooms_with_walls:
                RoomService.recalculate_room_boundary_from_walls(room.id)
            
            return Response(WallSerializer(merged_wall).data, status=status.HTTP_201_CREATED)
        except Wall.DoesNotExist:
            return Response({'error': 'One or more walls not found'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def toggle_gap_fill(self, request, pk=None):
        """Toggle gap-fill mode for a wall between rooms with different heights"""
        from .services import WallService
        
        try:
            wall = self.get_object()
            enabled = request.data.get('enabled', False)
            
            updated_wall = WallService.set_gap_fill_mode(wall, enabled)
            
            return Response(WallSerializer(updated_wall).data, status=status.HTTP_200_OK)
        except Wall.DoesNotExist:
            return Response({'error': 'Wall not found'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

class RoomViewSet(ShareScopedModelViewSet):
    queryset = Room.objects.all()
    serializer_class = RoomSerializer

    def get_queryset(self):
        """Optionally filter rooms by project ID"""
        project_id = self.request.query_params.get('project')
        # Heavy project refresh hits /rooms and RoomSerializer traverses nested relations
        # (ceiling/floor plans, zone plans, and panel collections). Prefetch these once
        # to avoid N+1 query bursts during refresh.
        queryset = Room.objects.select_related(
            'storey',
            'ceiling_plan',
            'floor_plan',
        ).prefetch_related(
            'walls',
            'ceiling_panels',
            'floor_panels',
            'ceiling_zones',
            'ceiling_zones__ceiling_plan',
            'ceiling_zones__ceiling_panels',
            'ceiling_plan__zone',
            'ceiling_plan__zone__ceiling_panels',
        )
        if project_id:
            queryset = queryset.filter(project_id=project_id)
        return queryset

    def create(self, request, *args, **kwargs):
        """Create a new room with validation and automatic height calculation"""
        import logging
        logger = logging.getLogger(__name__)
        
        try:
            logger.info(f"Creating room with data: {request.data}")
            RoomService.validate_room_points(request.data.get('room_points', []))
            room = RoomService.create_room_with_height(request.data)
            logger.info(f"Successfully created room {room.id} with height {room.height}")
            return Response(RoomSerializer(room).data, status=status.HTTP_201_CREATED)
        except ValueError as e:
            logger.error(f"Validation error creating room: {str(e)}")
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.error(f"Error creating room: {str(e)}")
            return Response({'error': f'An error occurred: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def update(self, request, *args, **kwargs):
        """Update a room with validation and wall height updates"""
        import logging
        logger = logging.getLogger(__name__)
        
        try:
            logger.info(f"Updating room with data: {request.data}")
            if 'room_points' in request.data:
                RoomService.validate_room_points(request.data.get('room_points', []))
            
            # Get the room instance
            room = self.get_object()
            logger.info(f"Found room to update: {room.id}, current height: {room.height}")
            
            # Update the room
            serializer = self.get_serializer(room, data=request.data, partial=kwargs.get('partial', False))
            serializer.is_valid(raise_exception=True)
            updated_room = serializer.save()
            logger.info(f"Updated room height to: {updated_room.height}")

            if updated_room.exclude_from_ceiling and request.data.get('exclude_from_ceiling') is True:
                from .services import CeilingService
                CeilingService.clear_room_ceiling_data(updated_room.id)
            
            # If height is being updated, update wall heights (unless allow_variable_wall_heights is enabled)
            # Pass the room's storey_id to prevent cross-level contamination
            height_changed = any(
                key in request.data and request.data.get(key) is not None
                for key in ('height', 'height_min', 'height_max')
            )
            if height_changed and not updated_room.allow_variable_wall_heights:
                wall_ids = list(updated_room.walls.values_list('id', flat=True))
                room_storey_id = updated_room.storey_id if updated_room.storey_id else None
                target_height = updated_room.height
                logger.info(f"Updating {len(wall_ids)} walls with new height: {target_height}, room storey: {room_storey_id}")
                updated_count = RoomService.update_wall_heights_for_room(wall_ids, target_height, room_storey_id=room_storey_id)
                logger.info(f"Successfully updated {updated_count} walls")
            elif updated_room.allow_variable_wall_heights and 'height' in request.data:
                logger.info(f"Skipping wall height update for room {updated_room.id} because allow_variable_wall_heights=True (for sloped roof)")
            
            # Recalculate boundaries when geometry may have changed (skip metadata-only PATCHes).
            # If the client sent room_points explicitly, keep that outline/order — do NOT
            # overwrite with wall-endpoint recalculation (breaks L-shapes / partition corners).
            metadata_only_fields = {
                'exclude_from_ceiling',
                'label_position',
                'remarks',
                'temperature',
                'temperature_min',
                'temperature_max',
            }
            room_points_provided = 'room_points' in request.data
            if room_points_provided:
                logger.info(
                    f"Skipping boundary recalculation for room {updated_room.id}: "
                    "client supplied room_points"
                )
            elif not set(request.data.keys()).issubset(metadata_only_fields):
                RoomService.recalculate_room_boundary_from_walls(updated_room.id)
                updated_room.refresh_from_db()
            
            # Update wall base elevations if room base elevation changed
            if 'base_elevation_mm' in request.data:
                from .services import WallService
                wall_ids = list(updated_room.walls.values_list('id', flat=True))
                if wall_ids:
                    WallService.update_wall_base_elevations(wall_ids)
                    logger.info(f"Updated base elevations for {len(wall_ids)} walls after room base elevation change")
            
            return Response(
                self.get_serializer(updated_room).data,
                status=status.HTTP_200_OK,
            )
        except ValueError as e:
            logger.error(f"Validation error updating room: {str(e)}")
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.error(f"Error updating room: {str(e)}")
            return Response({'error': f'An error occurred: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['patch'])
    def update_height(self, request, pk=None):
        """Update room height and all associated wall heights"""
        try:
            new_height = request.data.get('height')
            if new_height is None:
                return Response({'error': 'height is required'}, status=status.HTTP_400_BAD_REQUEST)
            
            room = RoomService.update_room_height(pk, new_height)
            return Response(RoomSerializer(room).data, status=status.HTTP_200_OK)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': f'An error occurred: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def calculate_min_height(self, request):
        """Calculate minimum wall height for given wall IDs"""
        try:
            wall_ids = request.data.get('wall_ids', [])
            min_height = RoomService.calculate_minimum_wall_height(wall_ids)
            return Response({'min_height': min_height}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': f'An error occurred: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def recalculate_boundaries(self, request):
        """Recalculate room boundaries for all rooms in a project"""
        try:
            project_id = request.data.get('project_id')
            if not project_id:
                return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
            
            updated_count = RoomService.recalculate_all_room_boundaries(project_id)
            return Response({
                'message': f'Successfully recalculated boundaries for {updated_count} rooms',
                'updated_count': updated_count
            }, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': f'An error occurred: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class FloorPanelViewSet(ShareScopedModelViewSet):
    queryset = FloorPanel.objects.all()
    serializer_class = FloorPanelSerializer

    def get_queryset(self):
        """Optionally filter floor panels by room ID or project ID"""
        room_id = self.request.query_params.get('room')
        project_id = self.request.query_params.get('project')
        
        if room_id:
            return FloorPanel.objects.filter(room_id=room_id)
        elif project_id:
            return FloorPanel.objects.filter(room__project_id=project_id)

        return super().get_queryset()

class FloorPlanViewSet(ShareScopedModelViewSet):
    queryset = FloorPlan.objects.all()
    serializer_class = FloorPlanSerializer

    def get_queryset(self):
        """Optionally filter floor plans by room ID or project ID"""
        room_id = self.request.query_params.get('room')
        project_id = self.request.query_params.get('project')
        
        if room_id:
            return FloorPlan.objects.filter(room_id=room_id)
        elif project_id:
            return FloorPlan.objects.filter(room__project_id=project_id)

        return super().get_queryset()

    @action(detail=False, methods=['post'])
    def analyze_floor_orientations(self, request):
        """Analyze different orientation strategies for floor panels"""
        project_id = request.data.get('project_id')
        panel_width = request.data.get('panel_width', 1150)
        panel_length = request.data.get('panel_length', 'auto')
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            orientation_analysis = FloorService.analyze_floor_orientation_strategies(
                project_id, panel_width, panel_length
            )
            
            if 'error' in orientation_analysis:
                return Response({'error': orientation_analysis['error']}, status=status.HTTP_400_BAD_REQUEST)
            
            return Response(orientation_analysis, status=status.HTTP_200_OK)
            
        except Exception as e:
            return Response({'error': f'Internal server error: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def generate_floor_plan(self, request):
        """Generate floor plan with intelligent panel placement (excluding walls)"""
        if not request.user.is_authenticated:
            return Response(
                {'error': 'Authentication required to generate floor plans.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        project_id = request.data.get('project_id')
        orientation_strategy = request.data.get('orientation_strategy', 'auto')
        panel_width = request.data.get('panel_width', 1150)
        panel_length = request.data.get('panel_length', 'auto')
        
        # Extract additional generation parameters
        custom_panel_length = request.data.get('custom_panel_length')
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            # Convert project_id to int if it's a string
            try:
                project_id = int(project_id)
            except (ValueError, TypeError):
                return Response({'error': 'project_id must be a valid integer'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Convert custom_panel_length to float if provided
            if custom_panel_length is not None:
                try:
                    custom_panel_length = float(custom_panel_length)
                except (ValueError, TypeError):
                    return Response({'error': 'custom_panel_length must be a valid number'}, status=status.HTTP_400_BAD_REQUEST)
            
            floor_plan = FloorService.generate_floor_plan(
                project_id, 
                orientation_strategy,
                panel_width,
                panel_length,
                custom_panel_length
            )
            
            if 'error' in floor_plan:
                return Response({'error': floor_plan['error']}, status=status.HTTP_400_BAD_REQUEST)
            
            return Response(floor_plan, status=status.HTTP_201_CREATED)
            
        except Exception as e:
            return Response({'error': f'Internal server error: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class CeilingPanelViewSet(ShareScopedModelViewSet):
    queryset = CeilingPanel.objects.all()
    serializer_class = CeilingPanelSerializer

    def get_queryset(self):
        """Optionally filter ceiling panels by room ID or project ID"""
        room_id = self.request.query_params.get('room')
        project_id = self.request.query_params.get('project')
        zone_id = self.request.query_params.get('zone')
        
        if room_id:
            return CeilingPanel.objects.filter(room_id=room_id)
        elif zone_id:
            return CeilingPanel.objects.filter(zone_id=zone_id)
        elif project_id:
            # Filter by project by getting rooms that belong to the project
            from django.db.models import Q
            return CeilingPanel.objects.filter(
                Q(room__project_id=project_id) | Q(zone__project_id=project_id)
            )
        
        return super().get_queryset()

class CeilingPlanViewSet(ShareScopedModelViewSet):
    queryset = CeilingPlan.objects.all()
    serializer_class = CeilingPlanSerializer

    def get_queryset(self):
        """Optionally filter ceiling plans by room ID or project ID"""
        room_id = self.request.query_params.get('room')
        project_id = self.request.query_params.get('project')
        zone_id = self.request.query_params.get('zone')
        
        if room_id:
            return CeilingPlan.objects.filter(room_id=room_id)
        elif zone_id:
            return CeilingPlan.objects.filter(zone_id=zone_id)
        elif project_id:
            from django.db.models import Q
            return CeilingPlan.objects.filter(
                Q(room__project_id=project_id) | Q(zone__project_id=project_id)
            )
        
        return super().get_queryset()

    @action(detail=False, methods=['post'])
    def generate_ceiling_plan(self, request):
        """Automatically generate ceiling plan for a room"""
        room_id = request.data.get('room_id')
        panel_length_option = request.data.get('panel_length_option', 1)  # Default to option 1
        
        if not room_id:
            return Response({'error': 'room_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        # Validate panel length option
        if panel_length_option not in [1, 2, 3, 4, 5]:
            return Response({'error': 'panel_length_option must be 1, 2, 3, 4, or 5'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            ceiling_plan = CeilingService.generate_ceiling_plan(room_id, panel_length_option)
            return Response(CeilingPlanSerializer(ceiling_plan).data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def analyze_project_heights(self, request):
        """Analyze project room heights and provide grouping recommendations"""
        project_id = request.query_params.get('project_id')
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            height_analysis = CeilingService.analyze_project_heights(project_id)
            return Response(height_analysis, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'])
    def analyze_orientations(self, request):
        """Stage 2: Analyze different panel orientation strategies"""
        project_id = request.data.get('project_id')
        panel_width = request.data.get('panel_width', 1150)
        panel_length = request.data.get('panel_length', CeilingService.DEFAULT_PANEL_LENGTH)
        ceiling_thickness = request.data.get('ceiling_thickness', 150)
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            # Convert project_id to int if it's a string
            try:
                project_id = int(project_id)
            except (ValueError, TypeError):
                return Response({'error': 'project_id must be a valid integer'}, status=status.HTTP_400_BAD_REQUEST)
            
            orientation_analysis = CeilingService.analyze_orientation_strategies(
                project_id, 
                panel_width, 
                panel_length, 
                ceiling_thickness
            )
            
            if 'error' in orientation_analysis:
                return Response({'error': orientation_analysis['error']}, status=status.HTTP_400_BAD_REQUEST)
            
            return Response(orientation_analysis, status=status.HTTP_200_OK)
            
        except Exception as e:
            return Response({'error': f'Internal server error: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def generate_enhanced_ceiling_plan(self, request):
        """Stage 3: Generate enhanced ceiling plan with intelligent panel placement"""
        project_id = request.data.get('project_id')
        orientation_strategy = request.data.get('orientation_strategy', 'auto')
        panel_width = request.data.get('panel_width', 1150)
        panel_length = request.data.get('panel_length', CeilingService.DEFAULT_PANEL_LENGTH)
        ceiling_thickness = request.data.get('ceiling_thickness', 150)
        
        # Extract additional generation parameters
        custom_panel_length = request.data.get('custom_panel_length')
        support_type = request.data.get('support_type', 'nylon')
        support_config = request.data.get('support_config', {})
        
        # Extract room-specific configuration (if provided)
        room_specific_config = request.data.get('room_specific_config')
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            # Convert project_id to int if it's a string
            try:
                project_id = int(project_id)
            except (ValueError, TypeError):
                return Response({'error': 'project_id must be a valid integer'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Convert custom_panel_length to float if provided
            if custom_panel_length is not None:
                try:
                    custom_panel_length = float(custom_panel_length)
                except (ValueError, TypeError):
                    return Response({'error': 'custom_panel_length must be a valid number'}, status=status.HTTP_400_BAD_REQUEST)
            
            enhanced_plan = CeilingService.generate_enhanced_ceiling_plan(
                project_id, 
                orientation_strategy,
                panel_width,
                panel_length,
                ceiling_thickness,
                custom_panel_length,
                support_type,
                support_config,
                room_specific_config
            )
            
            if 'error' in enhanced_plan:
                return Response({'error': enhanced_plan['error']}, status=status.HTTP_400_BAD_REQUEST)
            
            return Response(enhanced_plan, status=status.HTTP_201_CREATED)
            
        except Exception as e:
            return Response({'error': f'Internal server error: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def generate_project_ceiling_plan(self, request):
        """Generate ceiling plans for entire project using height-based grouping"""
        project_id = request.data.get('project_id')
        panel_length_option = request.data.get('panel_length_option', 1)
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        # Validate panel length option
        if panel_length_option not in [1, 2, 3, 4, 5]:
            return Response({'error': 'panel_length_option must be 1, 2, 3, 4, or 5'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            project_ceiling_plan = CeilingService.generate_project_ceiling_plan(project_id, panel_length_option)
            return Response(project_ceiling_plan, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def generate_project_report(self, request):
        """Stage 5: Generate comprehensive project ceiling report"""
        project_id = request.query_params.get('project_id')
        include_detailed = request.query_params.get('include_detailed', 'true').lower() == 'true'
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            report = CeilingService.generate_project_ceiling_report(project_id, include_detailed)
            return Response(report, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def export_report_csv(self, request):
        """Stage 5: Export ceiling report to CSV format"""
        project_id = request.query_params.get('project_id')
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            csv_data = CeilingService.export_ceiling_report_to_csv(project_id)
            if 'error' in csv_data:
                return Response({'error': csv_data['error']}, status=status.HTTP_400_BAD_REQUEST)
            
            # Return CSV as downloadable file
            from django.http import HttpResponse
            response = HttpResponse(csv_data['csv_content'], content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="{csv_data["filename"]}"'
            return response
            
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def visualization_data(self, request):
        """Stage 5: Get ceiling plan visualization data"""
        project_id = request.query_params.get('project_id')
        room_id = request.query_params.get('room_id')
        
        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            visualization_data = CeilingService.generate_ceiling_plan_visualization_data(project_id, room_id)
            return Response(visualization_data, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)


class CeilingZoneViewSet(ShareScopedModelViewSet):
    queryset = CeilingZone.objects.all().prefetch_related('rooms', 'ceiling_panels')
    serializer_class = CeilingZoneSerializer

    def get_queryset(self):
        project_id = self.request.query_params.get('project')
        queryset = super().get_queryset()
        if project_id:
            queryset = queryset.filter(project_id=project_id)
        return queryset

    def create(self, request, *args, **kwargs):
        project_id = request.data.get('project_id') or request.data.get('project')
        room_ids = request.data.get('room_ids', [])

        if not project_id:
            return Response({'error': 'project_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(room_ids, (list, tuple)) or len(room_ids) < 2:
            return Response({'error': 'Select at least two rooms to merge.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            result = CeilingService.create_ceiling_zone(project_id, room_ids, request.data)
            serializer = self.get_serializer(result['zone'])
            response_data = serializer.data
            response_data['leftover_stats'] = result['leftover_stats']
            response_data['orientation_used'] = result['orientation_used']
            response_data['waste_percentage'] = result['waste_percentage']
            return Response(response_data, status=status.HTTP_201_CREATED)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.exception('Failed to create ceiling zone')
            return Response({'error': f'Failed to create ceiling zone: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def destroy(self, request, *args, **kwargs):
        regenerate = request.query_params.get('regenerate', 'false').lower() == 'true'
        zone = self.get_object()
        try:
            CeilingService.delete_ceiling_zone(zone.id, regenerate_room_plans=regenerate)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.exception('Failed to delete ceiling zone')
            return Response({'error': f'Failed to delete ceiling zone: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='regenerate')
    def regenerate(self, request, pk=None):
        zone = self.get_object()
        try:
            generation_settings = request.data or {}
            result = CeilingService.regenerate_existing_ceiling_zone(zone, generation_settings)
            return Response(result, status=status.HTTP_200_OK)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.exception('Failed to regenerate ceiling zone')
            return Response({'error': f'Failed to regenerate ceiling zone: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class DoorViewSet(ShareScopedModelViewSet):
    queryset = Door.objects.prefetch_related('windows').all()
    serializer_class = DoorSerializer

    def get_queryset(self):
        """Optionally filter doors by project ID"""
        project_id = self.request.query_params.get('project')
        if project_id:
            return Door.objects.prefetch_related('windows').filter(project_id=project_id)
        return super().get_queryset()

    @action(detail=True, methods=['get'])
    def doors(self, request, pk=None):
        """Retrieve doors associated with a specific project"""
        try:
            project = Project.objects.get(pk=pk)
            doors = Door.objects.filter(project=project)
            serializer = DoorSerializer(doors, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Project.DoesNotExist:
            return Response({'error': 'Project not found'}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=False, methods=['post'])
    def create_door(self, request):
        """Create a new door with validation"""
        try:
            door = DoorService.create_door(request.data)
            return Response(DoorSerializer(door).data, status=status.HTTP_201_CREATED)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': f'An error occurred: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class WindowViewSet(ShareScopedModelViewSet):
    queryset = Window.objects.all()
    serializer_class = WindowSerializer

    def get_queryset(self):
        """Optionally filter windows by door ID"""
        door_id = self.request.query_params.get('door')
        if door_id:
            return Window.objects.filter(door_id=door_id)
        return super().get_queryset()

    def perform_create(self, serializer):
        """Validate window fits within door dimensions"""
        door = serializer.validated_data['door']
        window_width = serializer.validated_data['width']
        window_height = serializer.validated_data['height']
        position_x = serializer.validated_data['position_x']
        position_y = serializer.validated_data['position_y']
        
        # Check if window fits within door
        door_width = door.width
        door_height = door.height
        
        # Calculate window bounds
        window_left = (position_x - window_width / (2 * door_width)) * door_width
        window_right = (position_x + window_width / (2 * door_width)) * door_width
        window_bottom = (position_y - window_height / (2 * door_height)) * door_height
        window_top = (position_y + window_height / (2 * door_height)) * door_height
        
        if window_left < 0 or window_right > door_width:
            raise serializers.ValidationError("Window extends beyond door width")
        if window_bottom < 0 or window_top > door_height:
            raise serializers.ValidationError("Window extends beyond door height")
        
        serializer.save()

class WallWindowViewSet(ShareScopedModelViewSet):
    queryset = WallWindow.objects.all()
    serializer_class = WallWindowSerializer

    def get_queryset(self):
        """Optionally filter windows by wall ID"""
        wall_id = self.request.query_params.get('wall')
        if wall_id:
            return WallWindow.objects.filter(wall_id=wall_id)
        return super().get_queryset()

    def perform_create(self, serializer):
        """Validate window fits within wall dimensions"""
        wall = serializer.validated_data['wall']
        window_width = serializer.validated_data['width']
        window_height = serializer.validated_data['height']
        position_x = serializer.validated_data['position_x']
        position_y = serializer.validated_data['position_y']
        
        # Calculate wall length
        wall_length = ((wall.end_x - wall.start_x) ** 2 + (wall.end_y - wall.start_y) ** 2) ** 0.5
        wall_height = wall.height
        
        # Calculate window bounds
        window_left = (position_x - window_width / (2 * wall_length)) * wall_length
        window_right = (position_x + window_width / (2 * wall_length)) * wall_length
        window_bottom = (position_y - window_height / (2 * wall_height)) * wall_height
        window_top = (position_y + window_height / (2 * wall_height)) * wall_height
        
        if window_left < 0 or window_right > wall_length:
            raise serializers.ValidationError("Window extends beyond wall length")
        if window_bottom < 0 or window_top > wall_height:
            raise serializers.ValidationError("Window extends beyond wall height")
        
        serializer.save()

class IntersectionViewSet(ShareScopedModelViewSet):
    queryset = Intersection.objects.all()
    serializer_class = IntersectionSerializer

    def get_queryset(self):
        """Optionally filter intersections by project ID"""
        project_id = self.request.query_params.get('project') or self.request.query_params.get('projectid')
        if project_id:
            return Intersection.objects.filter(project_id=project_id)
        return super().get_queryset()

    def _sync_original_joints(self, project):
        if project is None:
            return
        from .project_versions import capture_original_edits_if_live_is_original
        capture_original_edits_if_live_is_original(project)

    def perform_create(self, serializer):
        intersection = serializer.save()
        self._sync_original_joints(intersection.project)

    def perform_update(self, serializer):
        intersection = serializer.save()
        self._sync_original_joints(intersection.project)

    def perform_destroy(self, instance):
        project = instance.project
        super().perform_destroy(instance)
        self._sync_original_joints(project)

    @action(detail=False, methods=['post'], url_path='set_joint')
    def set_joint(self, request):
        """Set the joining method for an intersection"""
        wall_1_id = request.data.get('wall_1')
        wall_2_id = request.data.get('wall_2')
        joining_method = request.data.get('joining_method')
        deduct_joining_thickness = request.data.get('deduct_joining_thickness', False)

        if not all([wall_1_id, wall_2_id, joining_method]):
            return Response(
                {'error': 'wall_1, wall_2, and joining_method are required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if isinstance(deduct_joining_thickness, str):
            deduct_joining_thickness = deduct_joining_thickness.strip().lower() in ('1', 'true', 'yes', 'on')
        else:
            deduct_joining_thickness = bool(deduct_joining_thickness)
        if joining_method != 'butt_in':
            deduct_joining_thickness = False

        try:
            wall_1 = Wall.objects.get(pk=wall_1_id)
            wall_2 = Wall.objects.get(pk=wall_2_id)
            
            # Check for existing intersection with either wall order (wall_1/wall_2 or wall_2/wall_1)
            # This prevents duplicate intersections for the same wall pair
            intersection = Intersection.objects.filter(
                project=wall_1.project
            ).filter(
                (Q(wall_1=wall_1) & Q(wall_2=wall_2)) | 
                (Q(wall_1=wall_2) & Q(wall_2=wall_1))
            ).first()
            
            if intersection:
                # Update existing intersection with user-specified wall order and joining method
                # The wall order matters for butt-in joints (wall_1 gets shortened)
                intersection.wall_1 = wall_1
                intersection.wall_2 = wall_2
                intersection.joining_method = joining_method
                intersection.deduct_joining_thickness = deduct_joining_thickness
                intersection.save()
            else:
                # Create new intersection with the provided wall order
                intersection = Intersection.objects.create(
                project=wall_1.project,
                wall_1=wall_1,
                wall_2=wall_2,
                    joining_method=joining_method,
                    deduct_joining_thickness=deduct_joining_thickness,
            )

            self._sync_original_joints(wall_1.project)
            return Response(IntersectionSerializer(intersection).data, status=status.HTTP_200_OK)
        except Wall.DoesNotExist:
            return Response({'error': 'One or more walls not found'}, status=status.HTTP_404_NOT_FOUND)


class WarehouseCatalogItemViewSet(ShareScopedModelViewSet):
    queryset = WarehouseCatalogItem.objects.select_related('project', 'room').all()
    serializer_class = WarehouseCatalogItemSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        project_id = self.request.query_params.get('project')
        if project_id:
            queryset = queryset.filter(project_id=project_id)
        return queryset

    @action(detail=False, methods=['post'])
    def sync(self, request):
        """Upsert lines from another stock system.

        Body: {project, items: [{external_id, sku, name, quantity, unit, group_name}]}
        Quantity and names are updated. A line the user already assigned to a room stays assigned.
        """
        project_id = request.data.get('project')
        rows = request.data.get('items') or []
        if not project_id:
            return Response({'error': 'project is required'}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(rows, list):
            return Response({'error': 'items must be a list'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            project = Project.objects.get(pk=project_id)
        except Project.DoesNotExist:
            return Response({'error': 'Project not found'}, status=status.HTTP_404_NOT_FOUND)

        saved = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get('name') or '').strip()
            external_id = str(row.get('external_id') or row.get('id') or '').strip()
            if not name or not external_id:
                continue
            defaults = {
                'name': name[:160],
                'sku': str(row.get('sku') or '')[:80],
                'quantity': row.get('quantity') or 0,
                'unit': str(row.get('unit') or 'pcs')[:20],
                'source': 'external',
            }
            if row.get('group_name'):
                defaults['group_name'] = str(row.get('group_name'))[:160]
            item, created = WarehouseCatalogItem.objects.get_or_create(
                project=project,
                external_id=external_id[:120],
                defaults={**defaults, 'include': False, 'stack_limit': row.get('stack_limit') or 10},
            )
            if not created:
                for field, value in defaults.items():
                    setattr(item, field, value)
                item.save()
            saved.append(item)
        return Response(WarehouseCatalogItemSerializer(saved, many=True).data)

    @action(detail=False, methods=['post'], url_path='import-file')
    def import_file(self, request):
        """Create room items from an Excel, CSV, or PDF list of names and quantities."""
        upload = request.FILES.get('file')
        project_id = request.data.get('project')
        room_id = request.data.get('room')
        if not upload:
            return Response({'error': 'Choose an Excel or PDF file.'}, status=status.HTTP_400_BAD_REQUEST)
        if not project_id:
            return Response({'error': 'project is required'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            project = Project.objects.get(pk=project_id)
        except Project.DoesNotExist:
            return Response({'error': 'Project not found'}, status=status.HTTP_404_NOT_FOUND)
        room = None
        if room_id:
            try:
                room = Room.objects.get(pk=room_id, project_id=project.id)
            except Room.DoesNotExist:
                return Response({'error': 'Room not found'}, status=status.HTTP_404_NOT_FOUND)
        try:
            parsed = parse_stock_file(upload.name, upload.read())
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        created = [
            WarehouseCatalogItem.objects.create(
                project=project,
                room=room,
                name=item['name'],
                quantity=item['quantity'],
                unit=item['unit'] or 'pcs',
                group_name=item.get('group_name') or '',
                length_mm=item.get('length_mm') or 0,
                include=room is not None,
                source='upload',
            )
            for item in parsed
        ]
        return Response(WarehouseCatalogItemSerializer(created, many=True).data)


def _door_on_wall(door):
    """Door position_x is a fraction along its wall, not a plan coordinate."""
    wall = door.linked_wall
    try:
        ratio = float(door.position_x)
    except (TypeError, ValueError):
        ratio = None
    if wall is not None and ratio is not None and -0.01 <= ratio <= 1.01:
        t = min(1.0, max(0.0, ratio))
        return (
            wall.start_x + (wall.end_x - wall.start_x) * t,
            wall.start_y + (wall.end_y - wall.start_y) * t,
        )
    return door.position_x, door.position_y


class WarehouseRackViewSet(ShareScopedModelViewSet):
    queryset = WarehouseRack.objects.select_related('project', 'room').all()
    serializer_class = WarehouseRackSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        project_id = self.request.query_params.get('project')
        room_id = self.request.query_params.get('room')
        if project_id:
            queryset = queryset.filter(project_id=project_id)
        if room_id:
            queryset = queryset.filter(room_id=room_id)
        return queryset

    @action(
        detail=False,
        methods=['get'],
        permission_classes=[AllowAny],
        authentication_classes=[],
    )
    def places(self, request):
        """Rack places for the warehouse system. Stock is not stored here."""
        expected = (os.environ.get('DRAWING_PLACES_TOKEN') or '').strip()
        supplied = (
            request.headers.get('X-Drawing-Token')
            or request.query_params.get('token')
            or ''
        ).strip()
        if (
            not expected
            or not supplied
            or len(supplied) != len(expected)
            or not hmac.compare_digest(supplied, expected)
        ):
            return Response(
                {'error': 'The drawing system has not shared its rack places.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        queryset = WarehouseRack.objects.all().order_by('id')
        project_id = request.query_params.get('project')
        room_id = request.query_params.get('room')
        if project_id:
            queryset = queryset.filter(project_id=project_id)
        if room_id:
            queryset = queryset.filter(room_id=room_id)
        racks = []
        places = []
        for rack in queryset:
            rows = rack_places(rack)
            places.extend(rows)
            racks.append({
                'id': rack.id,
                'name': rack.name,
                'room_id': rack.room_id,
                'rack_type': rack.rack_type,
                'length_mm': rack.length_mm,
                'width_mm': rack.width_mm,
                'height_mm': rack.height_mm,
                'position_x': rack.position_x,
                'position_y': rack.position_y,
                'rotation_deg': rack.rotation_deg,
                'origin': rows[0]['origin'] if rows else '',
                'place_count': len(rows),
                'max_length_mm': rack.length_mm,
            })
        return Response({'racks': racks, 'places': places})

    @action(detail=False, methods=['post'])
    def arrange(self, request):
        """Group the selected item list onto the room's racks and suggest extra racks."""
        project_id = request.data.get('project')
        room_id = request.data.get('room')
        if not project_id or not room_id:
            return Response({'error': 'project and room are required'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            room = Room.objects.get(pk=room_id, project_id=project_id)
        except Room.DoesNotExist:
            return Response({'error': 'Room not found'}, status=status.HTTP_404_NOT_FOUND)

        access = request.data.get('access') or 'person'
        if access not in ('person', 'forklift'):
            access = 'person'
        try:
            aisle_mm = float(request.data.get('aisle_mm') or (3000 if access == 'forklift' else 1000))
        except (TypeError, ValueError):
            aisle_mm = 1000

        rack_rows = list(WarehouseRack.objects.filter(project_id=project_id, room_id=room.id).order_by('id'))
        catalog = WarehouseCatalogItem.objects.filter(
            project_id=project_id,
            room_id=room.id,
            include=True,
        )
        item_rows = [
            {
                'id': item.id,
                'name': item.name,
                'quantity': item.quantity,
                'unit': item.unit,
                'group_name': item.group_name,
                'stack_limit': item.stack_limit,
                'length_mm': item.length_mm,
                'access': item.access,
                'preferred_rack': item.preferred_rack_id,
            }
            for item in catalog
        ]
        rack_dicts = [
            {
                'id': rack.id,
                'name': rack.name,
                'rack_type': rack.rack_type,
                'length_mm': rack.length_mm,
                'width_mm': rack.width_mm,
                'height_mm': rack.height_mm,
                'bay_count': rack.bay_count,
                'level_count': rack.level_count,
                'bay_width_mm': rack.bay_width_mm,
                'bay_widths_mm': list(rack.bay_widths_mm or []),
                'level_pitch_mm': rack.level_pitch_mm,
                'position_x': rack.position_x,
                'position_y': rack.position_y,
                'rotation_deg': rack.rotation_deg,
                'slot_limit': rack.slot_limit,
                'max_units': rack.max_units,
            }
            for rack in rack_rows
        ]
        if request.data.get('layout_room'):
            door_rows = Door.objects.filter(project_id=project_id).select_related('linked_wall')
            if room.storey_id and door_rows.filter(storey_id=room.storey_id).exists():
                door_rows = door_rows.filter(storey_id=room.storey_id)
            door_dicts = []
            for door in door_rows:
                door_x, door_y = _door_on_wall(door)
                door_dicts.append({'x': door_x, 'y': door_y, 'width': door.width})
            layout = layout_racks(room.room_points or [], rack_dicts, door_dicts, aisle_mm)
            by_id = {rack.id: rack for rack in rack_rows}
            for moved in layout['moved']:
                rack = by_id.get(moved.get('id'))
                if rack is None:
                    continue
                rack.position_x = moved['position_x']
                rack.position_y = moved['position_y']
                rack.rotation_deg = moved['rotation_deg']
                rack.save(update_fields=['position_x', 'position_y', 'rotation_deg', 'updated_at'])
                for row in rack_dicts:
                    if row.get('id') == rack.id:
                        row['position_x'] = rack.position_x
                        row['position_y'] = rack.position_y
                        row['rotation_deg'] = rack.rotation_deg
            notes = list(layout['notes'])
            arm_racks = [rack for rack in rack_rows if rack.rack_type == 'cantilever']
            if arm_racks:
                notes.append(
                    f'{len(arm_racks)} arm racks, {len(arm_racks) * 9} empty places. '
                    'The Warehouse tab puts the bars on those places.'
                )
            all_racks = WarehouseRack.objects.filter(project_id=project_id).order_by('id')
            return Response({
                'notes': notes,
                'floor_zone': layout.get('floor_zone'),
                'floor_areas': layout.get('floor_areas') or [],
                'sight_aisle': layout['sight_aisle'],
                'racks': WarehouseRackSerializer(all_racks, many=True).data,
            })
        room_height_mm = float(room.height or 3000)
        grow_levels = bool(request.data.get('grow_levels'))
        plan = arrange_warehouse(
            room.room_points or [],
            rack_dicts,
            item_rows,
            aisle_mm,
            access,
            room_height_mm=room_height_mm,
            grow_levels=grow_levels,
        )
        apply_items = bool(request.data.get('apply_items'))
        create_suggested = bool(request.data.get('create_suggested'))

        if apply_items or grow_levels:
            by_id = {rack.id: rack for rack in rack_rows}
            for state in plan['states']:
                rack = by_id.get(state['rack'].get('id'))
                if rack is None:
                    continue
                fields = ['updated_at']
                if apply_items or grow_levels:
                    rack.items = state['lines']
                    fields.append('items')
                if grow_levels:
                    rack.height_mm = state['rack'].get('height_mm') or rack.height_mm
                    rack.level_count = state['rack'].get('level_count') or rack.level_count
                    rack.level_pitch_mm = state['rack'].get('level_pitch_mm') or rack.level_pitch_mm
                    fields.extend(['height_mm', 'level_count', 'level_pitch_mm'])
                rack.save(update_fields=fields)

        created = []
        if create_suggested:
            for proposal in plan['suggested']:
                created.append(WarehouseRack.objects.create(
                    project_id=project_id,
                    room_id=room.id,
                    name=proposal['name'],
                    rack_type=proposal['rack_type'],
                    length_mm=proposal['length_mm'],
                    width_mm=proposal['width_mm'],
                    height_mm=proposal['height_mm'],
                    bay_count=proposal['bay_count'],
                    level_count=proposal['level_count'],
                    bay_width_mm=proposal['bay_width_mm'],
                    bay_widths_mm=proposal.get('bay_widths_mm') or [],
                    level_pitch_mm=proposal['level_pitch_mm'],
                    position_x=proposal.get('position_x') or 0,
                    position_y=proposal.get('position_y') or 0,
                    rotation_deg=0,
                    items=proposal.get('items') or [],
                ))

        preview = [
            {
                'rack_id': state['rack'].get('id'),
                'rack_name': state['rack'].get('name'),
                'items': state['lines'],
                'units': state['units'],
            }
            for state in plan['states']
        ]
        all_racks = WarehouseRack.objects.filter(project_id=project_id).order_by('id')
        suggested_payload = [
            {
                'name': rack['name'],
                'bay_count': rack['bay_count'],
                'level_count': rack['level_count'],
                'length_mm': rack['length_mm'],
                'width_mm': rack['width_mm'],
                'height_mm': rack['height_mm'],
                'fits': rack.get('fits', False),
                'items': rack.get('items') or [],
            }
            for rack in plan['suggested']
        ]
        unplaced_payload = [
            {
                'name': item.get('name'),
                'quantity': item.get('quantity'),
                'unit': item.get('unit') or 'pcs',
            }
            for item in plan['unplaced']
        ]
        return Response({
            'notes': plan['notes'],
            'placement_note': placement_note(
                preview,
                suggested_payload,
                unplaced_payload,
                plan.get('skipped') or [],
                [note for note in plan.get('notes') or [] if not str(note).startswith('Still not placed')],
            ),
            'preview': preview,
            'suggested_racks': suggested_payload,
            'unplaced': unplaced_payload,
            'created_rack_ids': [rack.id for rack in created],
            'level_up': plan.get('level_up'),
            'racks': WarehouseRackSerializer(all_racks, many=True).data,
        })


class PlanAnnotationViewSet(ShareScopedModelViewSet):
    queryset = PlanAnnotation.objects.select_related('project', 'storey', 'created_by').all()
    serializer_class = PlanAnnotationSerializer
    permission_classes = [PlanAnnotationPermission]

    def get_queryset(self):
        queryset = super().get_queryset()
        project_id = self.request.query_params.get('project')
        storey_id = self.request.query_params.get('storey')
        if project_id:
            queryset = queryset.filter(project_id=project_id)
        if storey_id:
            queryset = queryset.filter(storey_id=storey_id)
        return queryset

    def perform_create(self, serializer):
        user = self.request.user if self.request.user.is_authenticated else None
        serializer.save(created_by=user)