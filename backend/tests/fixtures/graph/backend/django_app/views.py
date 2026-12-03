from rest_framework.viewsets import ViewSet
from rest_framework.response import Response
from django.http import JsonResponse


class UserViewSet(ViewSet):
    def list(self, request):
        return Response([])

    def retrieve(self, request, pk=None):
        return Response({"id": pk})


def health(request, check_id):
    return JsonResponse({"check_id": check_id})
