"""UserFAISSIndex — pointer + metadata for the on-disk FAISS index that
backs each user's semantic expense search. The actual vectors live in a
binary file on disk; this row just tracks where it is and a parallel
metadata list so we can map FAISS positions back to Expense rows."""

import uuid

from django.conf import settings
from django.db import models


class UserFAISSIndex(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="faiss_index",
    )
    index_file_path = models.CharField(max_length=500)
    metadata = models.JSONField(default=list, blank=True)
    total_vectors = models.IntegerField(default=0)
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User FAISS index"
        verbose_name_plural = "User FAISS indexes"

    def __str__(self) -> str:
        return f"FAISS({self.user_id}) · {self.total_vectors} vectors"
