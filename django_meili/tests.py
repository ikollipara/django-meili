from io import StringIO
from random import uniform
from unittest import skip
from unittest.mock import patch

from django.core import management
from django.db import models, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import isolate_apps
from meilisearch import Client
from meilisearch.errors import MeilisearchApiError, MeilisearchCommunicationError
from posts.models import IndexNamePost, NonStandardIdPost, Post, PostNoGeo, UuidIdPost

from django_meili.models import IndexMixin, MeiliGeo
from django_meili.querysets import Radius

# Create your tests here.


def generate_random_coordinates():
    # Define the range of latitude and longitude
    min_lat, max_lat = -90.0, 90.0  # Range for latitude (-90 to 90 degrees)
    min_lon, max_lon = -180.0, 180.0  # Range for longitude (-180 to 180 degrees)

    # Generate random coordinates within the defined range
    latitude = uniform(min_lat, max_lat)
    longitude = uniform(min_lon, max_lon)

    return latitude, longitude


@isolate_apps("posts", attr_name="apps")
@override_settings(MEILISEARCH={"OFFLINE": True}, DEBUG=True)
class OfflineDjangoMeiliTestCase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        class PostNoGeo(IndexMixin, models.Model):
            """Model definition for Post."""

            title = models.CharField(max_length=255)
            body = models.TextField()

            class MeiliMeta:
                filterable_fields = ("title",)
                searchable_fields = ("id", "title", "body")
                displayed_fields = ("id", "title", "body")
                index_name = "posts_not_geo"

        class Post(IndexMixin, models.Model):
            """Model definition for Post."""

            title = models.CharField(max_length=255)
            body = models.TextField()
            lat = models.FloatField()
            lng = models.FloatField()

            def meili_geo(self) -> MeiliGeo:
                return {
                    "lat": self.lat,
                    "lng": self.lng,
                }

            class MeiliMeta:
                filterable_fields = ("title",)
                searchable_fields = ("id", "title", "body")
                displayed_fields = ("id", "title", "body")
                supports_geo = True

        cls.Post = Post
        cls.PostNoGeo = PostNoGeo
        return super().setUpTestData()

    def test_offline_is_set(self):
        from django.conf import settings

        self.assertTrue(settings.MEILISEARCH.get("OFFLINE", False))

    def test_offline_does_not_create_index(self):
        self.assertEqual(self.Post._meilisearch["tasks"], [])
        self.assertEqual(self.PostNoGeo._meilisearch["tasks"], [])


@override_settings(MEILISEARCH={"SYNC": True}, DEBUG=True)
class DjangoMeiliTestCase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.coordinates = generate_random_coordinates()
        with cls.captureOnCommitCallbacks(execute=True):
            cls.post = Post.objects.create(
                title="Hello World",
                body="This is a test post",
                lat=cls.coordinates[0],
                lng=cls.coordinates[1],
            )
            cls.post_no_geo = PostNoGeo.objects.create(
                title="Hello World", body="This is a test post"
            )

        return super().setUpTestData()

    @classmethod
    def tearDownClass(cls) -> None:
        from django_meili._client import client

        client.client.delete_index(Post._meilisearch["index_name"])
        client.client.delete_index(PostNoGeo._meilisearch["index_name"])
        return super().tearDownClass()

    def test_post_created(self):
        self.assertEqual(self.post.title, "Hello World")
        self.assertEqual(self.post.body, "This is a test post")

    def test_post_was_indexed(self):
        self.assertNotEqual(Post.meilisearch.count(), 0)

    def test_post_search_returns_post(self):
        self.assertEqual(
            Post.meilisearch.search("Hello World").first().title, "Hello World"
        )

    def test_bad_search_returns_nothing(self):
        self.assertEqual(Post.meilisearch.search("al;kdfja;lsdkfj").count(), 0)

    def test_post_search_can_be_filtered(self):
        self.assertEqual(
            Post.meilisearch.filter(title="Hello World").search().first().title,
            "Hello World",
        )

    def test_post_search_can_be_filtered_by_geo(self):
        self.assertEqual(
            Post.meilisearch.filter(
                Radius(self.coordinates[0], self.coordinates[1], 100)
            )
            .search()
            .first()
            .title,
            "Hello World",
        )

    def test_post_no_geo_throws_error_on_geo_filter(self):
        with self.assertRaises(TypeError):
            PostNoGeo.meilisearch.filter(Radius(0, 0, 100))

    def test_post_search_can_be_ordered_by_geo(self):
        self.assertEqual(
            Post.meilisearch.order_by(
                f"geoPoint({self.coordinates[0]}, {self.coordinates[1]})"
            )
            .search()
            .first()
            .title,
            "Hello World",
        )

    def test_post_no_geo_has_custom_index_name(self):
        self.assertEqual(PostNoGeo._meilisearch["index_name"], "posts_not_geo")

    @skip("Need to explore more of why I have this test...")
    def test_django_meili_only_makes_two_requests_per_index_creation(self):
        tasks = Post._meilisearch["tasks"]
        self.assertEqual(len(tasks), 2)
        tasks = PostNoGeo._meilisearch["tasks"]
        self.assertEqual(len(tasks), 2)

    def test_django_meili_does_not_sync_when_offline(self):
        post_no_geo_original_count = PostNoGeo.meilisearch.count()

        with self.captureOnCommitCallbacks(execute=True):
            post2 = Post.objects.create(
                title="Hello World",
                body="This is a test post",
                lat=self.coordinates[0],
                lng=self.coordinates[1],
            )
        post_updated_count = Post.meilisearch.count()
        with override_settings(MEILISEARCH={"OFFLINE": True}):
            PostNoGeo.objects.create(
                title="Hello World",
                body="This is a test post",
            )
            post2.delete()

        self.assertEqual(PostNoGeo.meilisearch.count(), post_no_geo_original_count)
        self.assertEqual(Post.meilisearch.count(), post_updated_count)


@override_settings(MEILISEARCH={"SYNC": True}, DEBUG=True)
class DjangoMeiliNonStandardIdTestCase(TestCase):
    target_model = NonStandardIdPost

    @classmethod
    def setUpTestData(cls) -> None:
        with cls.captureOnCommitCallbacks(execute=True):
            cls.post = cls.target_model.objects.create(
                title="Hello World",
                body="This is a test post",
            )

        return super().setUpTestData()

    @classmethod
    def tearDownClass(cls) -> None:
        from django_meili._client import client

        client.client.delete_index(cls.target_model._meilisearch["index_name"])
        return super().tearDownClass()

    def test_post_created(self):
        self.assertEqual(self.post.title, "Hello World")
        self.assertEqual(self.post.body, "This is a test post")

    def test_post_was_indexed(self):
        self.assertNotEqual(self.target_model.meilisearch.count(), 0)

    def test_post_search_returns_post(self):
        self.assertEqual(
            self.target_model.meilisearch.search("Hello World").first().title,
            "Hello World",
        )

    def test_crazy_id_present_in_serializer(self):
        # {'title': 'Hello World', 'body': 'This is a test post', 'crazy_id': 'WqzyCvZF'}
        self.assertEqual(
            list(
                self.target_model.meilisearch.search("Hello World")
                .first()
                .meili_serialize()
                .keys()
            ),
            ["title", "body", "crazy_id"],
        )

    def test_bad_search_returns_nothing(self):
        self.assertEqual(
            self.target_model.meilisearch.search("al;kdfja;lsdkfj").count(), 0
        )

    def test_post_search_can_be_filtered(self):
        self.assertEqual(
            self.target_model.meilisearch.filter(title="Hello World")
            .search()
            .first()
            .title,
            "Hello World",
        )


@override_settings(MEILISEARCH={"SYNC": True}, DEBUG=True)
class DjangoMeiliUuidTestCase(TestCase):
    target_model = UuidIdPost

    @classmethod
    def setUpTestData(cls) -> None:
        with cls.captureOnCommitCallbacks(execute=True):
            cls.post = cls.target_model.objects.create(
                title="Hello World",
                body="This is a test post",
            )

        return super().setUpTestData()

    @classmethod
    def tearDownClass(cls) -> None:
        from django_meili._client import client

        client.client.delete_index(cls.target_model._meilisearch["index_name"])
        return super().tearDownClass()

    def test_post_created(self):
        self.assertEqual(self.post.title, "Hello World")
        self.assertEqual(self.post.body, "This is a test post")

    def test_post_was_indexed(self):
        self.assertNotEqual(self.target_model.meilisearch.count(), 0)

    def test_post_search_returns_post(self):
        self.assertEqual(
            self.target_model.meilisearch.search("Hello World").first().title,
            "Hello World",
        )

    def test_id_present_in_serializer(self):
        # {'title': 'Hello World', 'body': 'This is a test post', 'crazy_id': 'WqzyCvZF'}
        self.assertEqual(
            list(
                self.target_model.meilisearch.search("Hello World")
                .first()
                .meili_serialize()
                .keys()
            ),
            ["title", "body"],
        )

    def test_bad_search_returns_nothing(self):
        self.assertEqual(
            self.target_model.meilisearch.search("al;kdfja;lsdkfj").count(), 0
        )

    def test_post_search_can_be_filtered(self):
        self.assertEqual(
            self.target_model.meilisearch.filter(title="Hello World")
            .search()
            .first()
            .title,
            "Hello World",
        )


@override_settings(MEILISEARCH={"SYNC": True}, DEBUG=True)
class DjangoMeiliSyncindexCommandTestCase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.out = StringIO()

        return super().setUpTestData()

    @classmethod
    def tearDownClass(cls) -> None:
        from django_meili._client import client

        client.client.delete_index(IndexNamePost._meilisearch["index_name"])
        return super().tearDownClass()

    def test_syncindex_command(self):
        self.assertEqual(IndexNamePost._meilisearch["index_name"], "custom_index_name")
        # index is in sync
        with self.captureOnCommitCallbacks(execute=True):
            IndexNamePost.objects.create(
                title="Hello World1", body="This is a test post1"
            )
        self.assertEqual(IndexNamePost.meilisearch.count(), 1)

        # index is out of sync
        with override_settings(MEILISEARCH={"OFFLINE": True}):
            IndexNamePost.objects.create(
                title="Hello World2", body="This is a test post2"
            )
        self.assertEqual(IndexNamePost.meilisearch.count(), 1)

        # index is in sync again
        management.call_command(
            "syncindex", f"posts.{IndexNamePost.__name__}", stdout=self.out
        )
        self.assertIn("Synced index for posts.IndexNamePost", self.out.getvalue())
        self.assertEqual(IndexNamePost.meilisearch.count(), 2)


@override_settings(MEILISEARCH={"SYNC": True}, DEBUG=True)
class DjangoMeiliClearindexCommandTestCase(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.out = StringIO()

        return super().setUpTestData()

    @classmethod
    def tearDownClass(cls) -> None:
        from django_meili._client import client

        client.client.delete_index(IndexNamePost._meilisearch["index_name"])
        return super().tearDownClass()

    def test_clearindex_command(self):
        self.assertEqual(IndexNamePost._meilisearch["index_name"], "custom_index_name")
        with self.captureOnCommitCallbacks(execute=True):
            IndexNamePost.objects.create(
                title="Hello World", body="This is a test post"
            )
        self.assertEqual(IndexNamePost.meilisearch.count(), 1)

        management.call_command(
            "clearindex", f"posts.{IndexNamePost.__name__}", stdout=self.out
        )
        self.assertIn(
            "Cleared index for <class 'posts.models.IndexNamePost'>",
            self.out.getvalue(),
        )
        self.assertEqual(IndexNamePost.meilisearch.count(), 0)


class _Rollback(Exception):
    """Raised inside an atomic block to roll it back."""


@override_settings(MEILISEARCH={"SYNC": True}, DEBUG=True)
class DjangoMeiliTransactionTestCase(TransactionTestCase):
    """Index writes follow the database transaction: only committed changes reach Meilisearch."""

    def setUp(self):
        """Start each test from an empty index."""
        from django_meili._client import client

        index = client.get_index(PostNoGeo._meilisearch["index_name"])
        client.wait_for_task(index.delete_all_documents().task_uid)

    def assert_indexed(self, post, indexed=True):
        """Assert whether the document for `post` is in the index."""
        from django_meili._client import client

        index = client.get_index(PostNoGeo._meilisearch["index_name"])
        try:
            index.get_document(post.pk)
            found = True
        except MeilisearchApiError:
            found = False
        self.assertEqual(found, indexed)

    @override_settings(MEILISEARCH={"SYNC": True, "ON_COMMIT": False})
    def test_on_commit_off_writes_inside_transaction(self):
        """With ON_COMMIT off, saves and deletes reach the index immediately, also when rolled back."""
        kept = PostNoGeo.objects.create(title="Kept", body="body")
        with self.assertRaises(_Rollback), transaction.atomic():
            ghost = PostNoGeo.objects.create(title="Ghost", body="body")
            self.assert_indexed(ghost)
            PostNoGeo.objects.get(pk=kept.pk).delete()
            self.assert_indexed(kept, indexed=False)
            raise _Rollback

        self.assert_indexed(ghost)
        self.assert_indexed(kept, indexed=False)

    def test_committed_save_is_indexed(self):
        """A committed save adds the document."""
        with transaction.atomic():
            post = PostNoGeo.objects.create(title="Committed", body="body")
        self.assert_indexed(post)

    def test_rolled_back_save_is_not_indexed(self):
        """A rolled-back save leaves no document behind."""
        with self.assertRaises(_Rollback), transaction.atomic():
            post = PostNoGeo.objects.create(title="Rolled back", body="body")
            raise _Rollback

        self.assertFalse(PostNoGeo.objects.filter(pk=post.pk).exists())
        self.assert_indexed(post, indexed=False)

    def test_rolled_back_delete_keeps_document(self):
        """A rolled-back delete keeps the document."""
        post = PostNoGeo.objects.create(title="Kept", body="body")
        with self.assertRaises(_Rollback), transaction.atomic():
            PostNoGeo.objects.get(pk=post.pk).delete()
            raise _Rollback

        self.assertTrue(PostNoGeo.objects.filter(pk=post.pk).exists())
        self.assert_indexed(post)

    def test_committed_delete_removes_document(self):
        """A committed delete removes the document."""
        post = PostNoGeo.objects.create(title="Deleted", body="body")
        with transaction.atomic():
            PostNoGeo.objects.get(pk=post.pk).delete()
        self.assert_indexed(post, indexed=False)

    def test_meilisearch_outage_does_not_roll_back_save(self):
        """An unreachable Meilisearch raises after commit and keeps the saved row."""
        from django_meili._client import client

        unreachable = Client("http://127.0.0.1:1", timeout=1)
        with (
            patch.object(client, "client", unreachable),
            self.assertRaises(MeilisearchCommunicationError),
            transaction.atomic(),
        ):
            PostNoGeo.objects.create(title="Outage", body="body")

        self.assertTrue(PostNoGeo.objects.filter(title="Outage").exists())

    def test_failed_task_raises_after_commit_in_debug(self):
        """With DEBUG on, a Meilisearch task that fails raises after the row is committed."""
        from django_meili._client import client

        index_name = NonStandardIdPost._meilisearch["index_name"]
        client.wait_for_task(
            client.client.create_index(index_name, {"primaryKey": "crazy_id"}).task_uid
        )
        self.addCleanup(client.client.delete_index, index_name)

        with self.assertRaises(Exception) as raised, transaction.atomic():
            NonStandardIdPost.objects.create(crazy_id="not valid!", title="t", body="b")

        self.assertIn("status='failed'", str(raised.exception))
        self.assertTrue(
            NonStandardIdPost.objects.filter(crazy_id="not valid!").exists()
        )
