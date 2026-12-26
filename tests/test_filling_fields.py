import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from operator import attrgetter
from pathlib import Path
from unittest.mock import patch

from django.core.validators import (
    URLValidator,
    validate_email,
    validate_ipv4_address,
    validate_ipv6_address,
    validate_ipv46_address,
)
from django.db import connection

import pytest

from model_bakery import baker
from model_bakery.content_types import BAKER_CONTENTTYPES
from model_bakery.gis import BAKER_GIS
from model_bakery.random_gen import MAX_LENGTH, gen_related
from tests.generic import generators, models


@pytest.fixture
def person():
    return baker.prepare(models.Person)


class TestChoices:
    def test_gender_uses_enum_choices(self, person):
        assert person.gender in models.Gender.values

    def test_occupation_uses_grouped_choices(self, person):
        occupations = [
            value for _, group in models.OCCUPATION_CHOICES for value, _ in group
        ]
        assert person.occupation in occupations


class TestPersonFields:
    @pytest.mark.parametrize("field_name", ["name", "nickname", "bio", "bio_summary"])
    def test_string_uses_field_length_or_default(self, person, field_name):
        value = getattr(person, field_name)
        field = models.Person._meta.get_field(field_name)
        assert isinstance(value, str)
        assert len(value) == (field.max_length or MAX_LENGTH)

    @pytest.mark.parametrize("field_name", ["name_hash", "short_hash", "raw_data"])
    def test_binary_uses_field_length_or_default(self, person, field_name):
        value = getattr(person, field_name)
        field = models.Person._meta.get_field(field_name)
        assert isinstance(value, bytes)
        assert len(value) == (field.max_length or 16)
        field.run_validators(value)

    @pytest.mark.parametrize(
        "field_name, expected_type",
        [
            ("duration_of_sleep", timedelta),
            ("birthday", date),
            ("appointment", datetime),
            ("birth_time", time),
            ("uuid", uuid.UUID),
            ("data", dict),
        ],
    )
    def test_generated_value_type(self, person, field_name, expected_type):
        assert type(getattr(person, field_name)) is expected_type

    def test_preserves_boolean_defaults(self, person):
        assert person.enjoy_jards_macale is True
        assert person.like_metal_music is False

    def test_respects_db_default(self):
        person = baker.prepare(models.Person, age=10)
        assert person.age == 10
        assert person.retirement_age == 20

    @pytest.mark.parametrize("field_name", ["blog", "short_blog"])
    def test_valid_url_within_max_length(self, person, field_name):
        url = getattr(person, field_name)
        assert len(url) <= models.Person._meta.get_field(field_name).max_length
        URLValidator()(url)

    @pytest.mark.parametrize("field_name", ["email", "short_email"])
    def test_valid_email_within_max_length(self, person, field_name):
        email = getattr(person, field_name)
        assert len(email) <= models.Person._meta.get_field(field_name).max_length
        validate_email(email)


class TestNumericFields:
    @pytest.mark.django_db
    def test_signed_integers_fit_database_fields(self):
        obj = baker.make(models.DummyIntModel)
        assert type(obj.small_int_field) is int
        assert -32768 <= obj.small_int_field <= 32767
        assert type(obj.int_field) is int
        assert -2147483648 <= obj.int_field <= 2147483647
        assert type(obj.big_int_field) is int
        assert -9223372036854775808 <= obj.big_int_field <= 9223372036854775807

    @pytest.mark.django_db
    def test_nonnegative_integers_fit_database_fields(self):
        obj = baker.make(models.DummyPositiveIntModel)
        assert type(obj.positive_small_int_field) is int
        assert 0 <= obj.positive_small_int_field <= 32767
        assert type(obj.positive_int_field) is int
        assert 0 <= obj.positive_int_field <= 2147483647
        assert type(obj.positive_big_int_field) is int
        assert 0 <= obj.positive_big_int_field <= 9223372036854775807

    def test_float_field(self):
        assert isinstance(baker.prepare(models.DummyNumbersModel).float_field, float)

    def test_decimal_field(self):
        assert isinstance(
            baker.prepare(models.DummyDecimalModel).decimal_field, Decimal
        )


def test_generates_valid_ip_addresses():
    obj = baker.prepare(models.DummyGenericIPAddressFieldModel)
    validate_ipv4_address(obj.ipv4_field)
    validate_ipv6_address(obj.ipv6_field)
    validate_ipv46_address(obj.ipv46_field)


@pytest.mark.skipif(
    not BAKER_CONTENTTYPES, reason="Django contenttypes framework is not installed"
)
class TestGenericForeignKey:
    @pytest.fixture(autouse=True)
    def clear_content_type_cache(self):
        """Clear ContentType cache to avoid stale entries from rolled-back transactions.

        pytest-django doesn't clear the ContentType cache between tests (unlike Site cache).
        This can cause FK violations on PostgreSQL when a cached ContentType references
        a pk that was created in a rolled-back transaction.
        See: https://github.com/pytest-dev/pytest-django/issues/1156
        """
        from django.contrib.contenttypes.models import ContentType

        ContentType.objects.clear_cache()

    @pytest.mark.django_db
    def test_content_type_field(self):
        from django.contrib.contenttypes.models import ContentType

        dummy = baker.make(models.DummyGenericForeignKeyModel)
        assert isinstance(dummy.content_type, ContentType)
        assert dummy.content_type.model_class() is not None

    @pytest.mark.django_db
    def test_with_content_object(self):
        from django.contrib.contenttypes.models import ContentType

        profile = baker.make(models.Profile)
        dummy = baker.make(
            models.DummyGenericForeignKeyModel,
            content_object=profile,
        )
        assert dummy.content_object == profile
        assert dummy.content_type == ContentType.objects.get_for_model(models.Profile)
        assert dummy.object_id == profile.pk

    @pytest.mark.django_db
    def test_with_content_object_none(self):
        dummy = baker.make(
            models.DummyGenericForeignKeyModel,
            content_object=None,
        )
        assert dummy.content_object is None

    def test_with_prepare(self):
        """Test that prepare() with GFK works without database access.

        This test intentionally lacks @pytest.mark.django_db to verify
        that no queries are executed. If any DB access occurs, pytest-django
        will raise "Database access not allowed".

        Note: content_object is not set in prepare mode because
        GenericForeignKey's descriptor would trigger DB access.
        We can only verify content_type fields and object_id.
        """
        profile = baker.prepare(models.Profile, id=1)
        with pytest.warns(UserWarning, match="Database access disabled"):
            dummy = baker.prepare(
                models.DummyGenericForeignKeyModel, content_object=profile
            )
        assert dummy.content_type.app_label == "generic"
        assert dummy.content_type.model == "profile"
        assert dummy.object_id == profile.pk == 1

    @pytest.mark.django_db
    def test_with_iter(self):
        """
        Ensures private_fields are included in ``Baker.get_fields()``.

        Otherwise, calling ``next()`` when a GFK is in ``iterator_attrs``
        would be bypassed.
        """
        from django.contrib.contenttypes.models import ContentType

        objects = baker.make(models.Profile, _quantity=2)
        dummies = baker.make(
            models.DummyGenericForeignKeyModel,
            content_object=iter(objects),
            _quantity=2,
        )

        expected_content_type = ContentType.objects.get_for_model(models.Profile)

        assert dummies[0].content_object == objects[0]
        assert dummies[0].content_type == expected_content_type
        assert dummies[0].object_id == objects[0].pk

        assert dummies[1].content_object == objects[1]
        assert dummies[1].content_type == expected_content_type
        assert dummies[1].object_id == objects[1].pk

    @pytest.mark.django_db
    def test_with_none_in_iter(self):
        from django.contrib.contenttypes.models import ContentType

        profile = baker.make(models.Profile)
        dummies = baker.make(
            models.DummyGenericForeignKeyModel,
            content_object=iter((None, profile)),
            _quantity=2,
        )

        expected_content_type = ContentType.objects.get_for_model(models.Profile)

        assert dummies[0].content_object is None

        assert dummies[1].content_object == profile
        assert dummies[1].content_type == expected_content_type
        assert dummies[1].object_id == profile.pk

    @pytest.mark.django_db
    def test_with_fill_optional(self):
        from django.contrib.contenttypes.models import ContentType

        dummy = baker.make(models.DummyGenericForeignKeyModel, _fill_optional=True)
        assert isinstance(dummy.content_type, ContentType)
        assert dummy.content_type.model_class() is not None

    @pytest.mark.django_db
    def test_with_fill_optional_but_content_object_none(self):
        dummy = baker.make(
            models.GenericForeignKeyModelWithOptionalData,
            content_object=None,
            _fill_optional=True,
        )
        assert dummy.content_object is None
        assert dummy.content_type is None
        assert dummy.object_id is None


class TestForeignKeyDefaults:
    @pytest.mark.django_db
    def test_filling_foreignkey_with_default_id(self):
        dummy = baker.make(models.RelatedNamesWithDefaultsModel)
        assert dummy.cake.__class__.objects.count() == 1
        assert dummy.cake.id == models.get_default_cake_id()
        assert dummy.cake.name == "Muffin"

    @pytest.mark.django_db
    def test_filling_foreignkey_with_default_id_with_custom_arguments(self):
        dummy = baker.make(
            models.RelatedNamesWithDefaultsModel, cake__name="Baumkuchen"
        )
        assert dummy.cake.__class__.objects.count() == 1
        assert dummy.cake.id == dummy.cake.__class__.objects.get().id
        assert dummy.cake.name == "Baumkuchen"

    @pytest.mark.django_db
    def test_filling_foreignkey_with_default_id_and_fill_optional(self):
        dummy = baker.make(models.RelatedNamesWithDefaultsModel, _fill_optional=True)
        assert dummy.cake.__class__.objects.count() == 1
        assert dummy.cake.id == models.get_default_cake_id()
        assert dummy.cake.name == "Muffin"


class TestOptionalForeignKey:
    @pytest.mark.django_db
    def test_not_filling_optional_foreignkey(self):
        dummy = baker.make(models.RelatedNamesWithEmptyDefaultsModel)
        assert dummy.cake is None

    @pytest.mark.django_db
    def test_filling_optional_foreignkey_implicitly(self):
        dummy = baker.make(
            models.RelatedNamesWithEmptyDefaultsModel, cake__name="Carrot cake"
        )
        assert dummy.cake.__class__.objects.count() == 1
        assert dummy.cake.name == "Carrot cake"


@pytest.fixture
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    with patch("django.db.models.fields.files.datetime") as clock:
        clock.datetime.now.return_value = datetime(2024, 3, 5)
        yield tmp_path


@pytest.mark.django_db
class TestFileFields:
    def test_creates_file(self, media_root):
        obj = baker.make(models.DummyFileFieldModel, _create_files=True)
        path = Path(obj.file_field.path)
        assert path == media_root / "2024/03/05/mock_file.txt"
        assert path.is_file()

    def test_creates_nested_file(self, media_root):
        obj = baker.make(models.NestedFileFieldModel, _create_files=True)
        path = Path(obj.attached_file.file_field.path)
        assert path == media_root / "2024/03/05/mock_file.txt"
        assert path.is_file()

    @pytest.mark.skipif(not models.has_pil, reason="PIL is required to test ImageField")
    def test_creates_image_with_dimensions(self, media_root):
        obj = baker.make(models.DummyImageFieldModel, _create_files=True)
        path = Path(obj.image_field.path)
        assert path == media_root / "2024/03/05/mock_img.jpeg"
        assert path.is_file()
        assert obj.image_field.width
        assert obj.image_field.height

    @pytest.mark.parametrize(
        "model, field_path",
        [
            (models.DummyFileFieldModel, "file_field"),
            (models.NestedFileFieldModel, "attached_file.file_field"),
            pytest.param(
                models.DummyImageFieldModel,
                "image_field",
                marks=pytest.mark.skipif(
                    not models.has_pil, reason="PIL is required to test ImageField"
                ),
            ),
        ],
    )
    def test_skips_files_by_default(self, media_root, model, field_path):
        obj = baker.make(model)
        assert not attrgetter(field_path)(obj)
        assert not list(media_root.iterdir())


class TestCustomFields:
    @pytest.fixture(autouse=True)
    def isolate_registered_generators(self, monkeypatch):
        monkeypatch.setattr(
            baker.generators, "user_mapping", baker.generators.user_mapping.copy()
        )

    def test_rejects_field_without_generator(self):
        with pytest.raises(TypeError):
            baker.prepare(models.CustomFieldWithoutGeneratorModel)

    @pytest.mark.parametrize(
        "generator",
        [generators.gen_value_string, "tests.generic.generators.gen_value_string"],
    )
    def test_settings_accept_callable_or_import_path(self, settings, generator):
        settings.BAKER_CUSTOM_FIELDS_GEN = {
            "tests.generic.fields.CustomFieldWithGenerator": generator
        }
        assert (
            baker.prepare(models.CustomFieldWithGeneratorModel).custom_value == "value"
        )

    def test_settings_resolve_foreign_key_generator(self, settings):
        settings.BAKER_CUSTOM_FIELDS_GEN = {
            "tests.generic.fields.CustomForeignKey": "model_bakery.random_gen.gen_related"
        }
        obj = baker.prepare(
            models.CustomForeignKeyWithGeneratorModel, custom_fk__email="a@b.com"
        )
        assert obj.custom_fk.email == "a@b.com"

    @pytest.mark.parametrize(
        "generator",
        [generators.gen_value_string, "tests.generic.generators.gen_value_string"],
    )
    def test_register_callable_or_import_path(self, generator):
        baker.generators.add("tests.generic.fields.CustomFieldWithGenerator", generator)
        assert (
            baker.prepare(models.CustomFieldWithGeneratorModel).custom_value == "value"
        )

    def test_register_foreign_key_generator(self):
        baker.generators.add("tests.generic.fields.CustomForeignKey", gen_related)
        obj = baker.prepare(
            models.CustomForeignKeyWithGeneratorModel, custom_fk__email="a@b.com"
        )
        assert obj.custom_fk.email == "a@b.com"

    def test_override_default_char_field_generator(self):
        baker.generators.add("django.db.models.fields.CharField", lambda: "Some value")
        assert baker.prepare(models.Person).name == "Some value"


@pytest.mark.django_db
def test_auto_field_gets_integer_id():
    assert isinstance(baker.make(models.DummyEmptyModel).id, int)


@pytest.fixture
def saved_person(db):
    return baker.make(models.Person)


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="PostgreSQL specific tests"
)
class TestPostgreSQLFields:
    @pytest.mark.parametrize("field_name", ["ci_char", "ci_text", "ci_text_max_length"])
    def test_case_insensitive_text_length(self, saved_person, field_name):
        field = models.Person._meta.get_field(field_name)
        value = getattr(saved_person, field_name)
        assert isinstance(value, str)
        assert len(value) == (field.max_length or MAX_LENGTH)

    def test_case_insensitive_email(self, saved_person):
        validate_email(saved_person.ci_email)

    @pytest.mark.parametrize(
        "field_name, bound_type",
        [
            ("decimal_range", Decimal),
            ("int_range", int),
            ("bigint_range", int),
            ("date_range", date),
            ("datetime_range", datetime),
        ],
    )
    def test_range_has_ordered_bounds(self, saved_person, field_name, bound_type):
        field = models.Person._meta.get_field(field_name)
        value = getattr(saved_person, field_name)
        assert isinstance(value, field.range_type)
        assert type(value.lower) is bound_type
        assert type(value.upper) is bound_type
        assert value.lower < value.upper

    def test_fill_arrayfield_with_empty_array(self, saved_person):
        assert saved_person.acquaintances == []

    def test_fill_hstorefield_with_empty_dict(self, saved_person):
        assert saved_person.hstore_data == {}


@pytest.mark.skipif(not BAKER_GIS, reason="GIS support required for GIS fields")
@pytest.mark.parametrize(
    "field_name",
    [
        "point",
        "line_string",
        "polygon",
        "multi_point",
        "multi_line_string",
        "multi_polygon",
        "geom",
        "geom_collection",
    ],
)
def test_generates_valid_geometry(saved_person, field_name):
    geometry = getattr(saved_person, field_name)
    assert geometry.valid, geometry.valid_reason
