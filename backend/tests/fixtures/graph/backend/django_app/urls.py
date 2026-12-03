from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import UserViewSet, health

router = DefaultRouter()
router.register("users", UserViewSet, basename="user")
urlpatterns = [
    path("v2/", include(router.urls)),
    path("health/<int:check_id>/", health),
]
