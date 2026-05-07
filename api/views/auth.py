from rest_framework.permissions import AllowAny
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
    TokenVerifyView,
)

from ..throttles import AuthThrottle


class ThrottledTokenObtainPairView(TokenObtainPairView):
    permission_classes = (AllowAny,)
    throttle_classes = (AuthThrottle,)


class ThrottledTokenRefreshView(TokenRefreshView):
    permission_classes = (AllowAny,)
    throttle_classes = (AuthThrottle,)


class ThrottledTokenVerifyView(TokenVerifyView):
    permission_classes = (AllowAny,)
    throttle_classes = (AuthThrottle,)
