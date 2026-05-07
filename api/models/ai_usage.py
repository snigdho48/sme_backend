from django.conf import settings
from django.db import models


class AIUsageDaily(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_usage_daily",
    )
    usage_date = models.DateField()
    feature = models.CharField(max_length=40, default="general")
    request_count = models.PositiveIntegerField(default=0)
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    total_tokens = models.PositiveIntegerField(default=0)
    model = models.CharField(max_length=100, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "usage_date", "feature")
        ordering = ("-usage_date", "-updated_at")

    def __str__(self):
        return (
            f"AIUsageDaily(user={self.user_id}, date={self.usage_date}, "
            f"feature={self.feature}, total_tokens={self.total_tokens})"
        )
