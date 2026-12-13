from django.contrib.auth import get_user_model
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .models import audit


class LoginSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        User = get_user_model()
        identity = attrs.get(self.username_field, "")
        if "@" in identity:
            match = User.objects.filter(email__iexact=identity, is_active=True).first()
            if match:
                attrs[self.username_field] = match.get_username()
        try:
            data = super().validate(attrs)
        except AuthenticationFailed:
            audit(None, "login_failed", summary=f"Failed sign-in for {identity[:120]}")
            raise
        audit(self.user, "login_succeeded", summary="User signed in")
        data["user"] = {
            "id": self.user.pk,
            "username": self.user.get_username(),
            "display_name": self.user.get_full_name() or self.user.get_username(),
            "roles": list(self.user.groups.values_list("name", flat=True)),
            "is_admin": self.user.is_superuser,
        }
        return data
