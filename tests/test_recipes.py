from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, router

import pytest

from model_bakery import baker
from model_bakery.exceptions import InvalidQuantityException, RecipeIteratorEmpty
from model_bakery.recipe import Recipe, RecipeForeignKey, foreign_key, related, seq
from model_bakery.timezone import tz_aware
from tests.generic.baker_recipes import SmallDogRecipe, pug
from tests.generic.models import (
    TEST_TIME,
    Dog,
    DummyBlankFieldsModel,
    DummyNullFieldsModel,
    DummyNumbersModel,
    ModelWithAutoNowFields,
    ModelWithFilteredManager,
    NonStandardManager,
    Person,
    Profile,
    ProfileDetails,
    ProfileDetailsExtra,
    User,
)


@pytest.fixture
def person_attributes():
    return {
        "name": "John Doe",
        "nickname": "joe",
        "age": 18,
        "bio": "Someone in the crowd",
        "birthday": TEST_TIME.date(),
        "appointment": tz_aware(TEST_TIME),
        "blog": "https://joe.example.com",
        "days_since_last_login": 4,
        "birth_time": TEST_TIME.time(),
        "data": {"one": 1},
    }


@pytest.fixture
def person_recipe(person_attributes):
    return Recipe(Person, **person_attributes)


class TestRecipeFinder:
    @pytest.mark.parametrize(
        "path, expected_name",
        [
            ("generic.person", "John Doe"),
            ("tests.generic.person", "John Doe"),
            ("uninstalled.person", "Uninstalled"),
            ("tests.uninstalled.person", "Uninstalled"),
        ],
    )
    def test_prepare_resolves_recipe(self, path, expected_name):
        person = baker.prepare_recipe(path)
        assert isinstance(person, Person)
        assert person.name == expected_name

    def test_rejects_path_without_module(self):
        with pytest.raises(ValueError):
            baker.prepare_recipe("person")


class TestDefiningRecipes:
    @pytest.mark.parametrize(
        "method", [pytest.param("make", marks=pytest.mark.django_db), "prepare"]
    )
    @pytest.mark.parametrize(
        "overrides", [{}, {"name": "Guido", "age": 56}], ids=["defaults", "overrides"]
    )
    def test_applies_recipe_attributes(self, person_attributes, method, overrides):
        expected = {**person_attributes, **overrides}
        person_recipe = Recipe(Person, **person_attributes)
        person = getattr(person_recipe, method)(**overrides)
        assert {field: getattr(person, field) for field in expected} == expected
        assert person.data is not expected["data"]
        assert (person.pk is not None) == (method == "make")

    @pytest.mark.django_db
    def test_calls_generator_once_per_make(self):
        generate = Mock(side_effect=["first", "second"])
        recipe = Recipe(DummyBlankFieldsModel, blank_char_field=generate)
        assert recipe.make().blank_char_field == "first"
        assert recipe.make().blank_char_field == "second"

    @pytest.mark.django_db
    def test_calls_generator_once_per_item(self):
        generate = Mock(side_effect=["first", "second", "third"])
        recipe = Recipe(DummyBlankFieldsModel, blank_char_field=generate)
        items = recipe.make(_quantity=3)
        assert [item.blank_char_field for item in items] == ["first", "second", "third"]

    @pytest.mark.parametrize(
        "method", [pytest.param("make", marks=pytest.mark.django_db), "prepare"]
    )
    def test_generates_missing_required_fields(self, method):
        recipe = Recipe(Person, name="John Doe")
        person = getattr(recipe, method)()
        assert person.name == "John Doe"
        assert person.nickname
        assert isinstance(person.age, int)
        assert person.bio
        assert person.birthday
        assert person.appointment
        assert person.blog
        assert isinstance(person.days_since_last_login, int)
        assert (person.pk is not None) == (method == "make")

    @pytest.mark.django_db
    def test_recipe_resolves_string_model_for_each_item(self):
        people = Recipe("generic.Person", name=seq("foo")).make(_quantity=5)
        assert [person.name for person in people] == [
            "foo1",
            "foo2",
            "foo3",
            "foo4",
            "foo5",
        ]

    @pytest.mark.django_db
    def test_recipe_dict_attribute_isolation(self, person_recipe):
        person1 = person_recipe.make()
        person2 = person_recipe.make()
        person2.data["two"] = 2
        person3 = person_recipe.make()

        # Mutation on instances must have no side effect on their recipe definition,
        # or on other instances of the same recipe.
        assert person1.data == {"one": 1}
        assert person2.data == {"one": 1, "two": 2}
        assert person3.data == {"one": 1}

    @pytest.mark.skipif(
        connection.vendor != "postgresql", reason="PostgreSQL specific tests"
    )
    @pytest.mark.django_db
    def test_recipe_list_attribute_isolation(self, person_recipe):
        pg_person_recipe = person_recipe.extend(acquaintances=[1, 2, 3])
        person1 = pg_person_recipe.make()
        person2 = pg_person_recipe.make()
        person2.acquaintances.append(4)
        person3 = pg_person_recipe.make()

        # Mutation on instances must have no side effect on their recipe definition,
        # or on other instances of the same recipe.
        assert person1.acquaintances == [1, 2, 3]
        assert person2.acquaintances == [1, 2, 3, 4]
        assert person3.acquaintances == [1, 2, 3]


class TestExecutingRecipes:
    """Tests for calling recipes defined in baker_recipes.py."""

    @pytest.mark.django_db
    def test_model_with_foreign_key(self):
        dog = baker.make_recipe("tests.generic.dog")
        assert dog.breed == "Pug"
        assert isinstance(dog.owner, Person)
        assert dog.owner.id

        dog = baker.prepare_recipe("tests.generic.dog")
        assert dog.breed == "Pug"
        assert isinstance(dog.owner, Person)
        assert dog.owner.id is None

        dog = baker.prepare_recipe("tests.generic.dog", _save_related=True)
        assert dog.breed == "Pug"
        assert isinstance(dog.owner, Person)
        assert dog.owner.id

        dogs = baker.make_recipe("tests.generic.dog", _quantity=2)
        owner = dogs[0].owner
        for dog in dogs:
            assert dog.breed == "Pug"
            assert dog.owner == owner

    @pytest.mark.django_db
    def test_model_with_foreign_key_as_str(self):
        dog = baker.make_recipe("tests.generic.other_dog")
        assert dog.breed == "Basset"
        assert isinstance(dog.owner, Person)
        assert dog.owner.id

        dog = baker.prepare_recipe("tests.generic.other_dog")
        assert dog.breed == "Basset"
        assert isinstance(dog.owner, Person)
        assert dog.owner.id is None

    @pytest.mark.django_db
    def test_make_recipe_with_quantity_parameter(self):
        people = baker.make_recipe("tests.generic.person", _quantity=3)
        assert len(people) == 3
        for person in people:
            assert isinstance(person, Person)
            assert person.id

    @pytest.mark.django_db
    def test_make_extended_recipe(self):
        extended_dog = baker.make_recipe("tests.generic.extended_dog")
        assert extended_dog.breed == "Super basset"
        # No side effects happened due to a recipe extension
        base_dog = baker.make_recipe("tests.generic.dog")
        assert base_dog.breed == "Pug"

    @pytest.mark.django_db
    def test_extended_recipe_type(self):
        assert isinstance(pug, SmallDogRecipe)

    @pytest.mark.django_db
    def test_save_related_instances_on_prepare_recipe(self):
        dog = baker.prepare_recipe("tests.generic.homeless_dog")
        assert not dog.id
        assert not dog.owner_id

        dog = baker.prepare_recipe("tests.generic.homeless_dog", _save_related=True)
        assert not dog.id
        assert dog.owner.id

    @pytest.mark.django_db
    def test_make_recipe_with_quantity_parameter_respecting_model_args(self):
        people = baker.make_recipe(
            "tests.generic.person", _quantity=3, name="Dennis Ritchie", age=70
        )
        assert len(people) == 3
        for person in people:
            assert person.name == "Dennis Ritchie"
            assert person.age == 70

    def test_make_recipe_raises_correct_exception_if_invalid_quantity(self):
        with pytest.raises(InvalidQuantityException):
            baker.make_recipe("tests.generic.person", _quantity="hi")
        with pytest.raises(InvalidQuantityException):
            baker.make_recipe("tests.generic.person", _quantity=-1)

    def test_prepare_recipe_with_quantity_parameter(self):
        people = baker.prepare_recipe("tests.generic.person", _quantity=3)
        assert len(people) == 3
        for person in people:
            assert isinstance(person, Person)
            assert person.id is None

    def test_prepare_recipe_with_quantity_parameter_respecting_model_args(self):
        people = baker.prepare_recipe(
            "tests.generic.person", _quantity=3, name="Dennis Ritchie", age=70
        )
        assert len(people) == 3
        for person in people:
            assert person.name == "Dennis Ritchie"
            assert person.age == 70

    def test_prepare_recipe_raises_correct_exception_if_invalid_quantity(self):
        with pytest.raises(InvalidQuantityException):
            baker.prepare_recipe("tests.generic.person", _quantity="hi")
        with pytest.raises(InvalidQuantityException):
            baker.prepare_recipe("tests.generic.person", _quantity=-1)

    def test_import_recipe_inside_deeper_modules(self):
        recipe_name = "tests.generic.tests.sub_package.person"
        person = baker.prepare_recipe(recipe_name)
        assert person.name == "John Deeper"

    @pytest.mark.django_db
    def test_pass_save_kwargs(self):
        owner = baker.make(Person)

        dog = baker.make_recipe(
            "tests.generic.overwritten_save", _save_kwargs={"owner": owner}
        )
        assert owner == dog.owner

    @pytest.mark.django_db
    def test_pass_save_kwargs_in_recipe_definition(self):
        dog = baker.make_recipe("tests.generic.with_save_kwargs")
        assert dog.breed == "updated_breed"

    @pytest.mark.django_db
    def test_ip_fields_with_start(self):
        first, second = baker.make_recipe("tests.generic.ip_fields", _quantity=2)

        assert first.ipv4_field == "127.0.0.2"
        assert first.ipv6_field == "2001:12f8:0:28::4"
        assert second.ipv4_field == "127.0.0.4"
        assert second.ipv6_field == "2001:12f8:0:28::6"


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["make", "prepare"])
def test_recipe_fill_optional_related_path(method):
    recipe = Recipe(
        DummyNullFieldsModel,
        null_foreign_key=foreign_key(Recipe(DummyBlankFieldsModel)),
    )
    result = getattr(recipe, method)(
        _fill_optional=["null_foreign_key__blank_char_field"]
    )
    assert len(result.null_foreign_key.blank_char_field) == 50
    assert result.null_foreign_key.blank_text_field == ""


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["make", "prepare"])
def test_recipe_fill_optional_preserves_explicit_relation(method):
    existing = baker.make(DummyBlankFieldsModel)
    recipe = Recipe(
        DummyNullFieldsModel,
        null_foreign_key=foreign_key(Recipe(DummyBlankFieldsModel)),
    )
    result = getattr(recipe, method)(
        _fill_optional=["null_foreign_key__blank_char_field"], null_foreign_key=existing
    )
    assert result.null_foreign_key == existing
    assert existing.blank_char_field == ""


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["make", "prepare"])
def test_recipe_fill_optional_respects_explicit_nested_override(method):
    recipe = Recipe(
        DummyNullFieldsModel,
        null_foreign_key=foreign_key(Recipe(DummyBlankFieldsModel)),
        _fill_optional=["null_foreign_key__blank_char_field"],
    )
    result = getattr(recipe, method)(
        null_foreign_key___fill_optional=["blank_text_field"],
    )
    assert result.null_foreign_key.blank_char_field == ""
    assert len(result.null_foreign_key.blank_text_field) == 300
    # The override applies only to this call, not to the reusable recipe.
    result = getattr(recipe, method)()
    assert len(result.null_foreign_key.blank_char_field) == 50
    assert result.null_foreign_key.blank_text_field == ""


@pytest.mark.django_db
def test_recipe_fill_optional_validates_before_creating_relation(
    django_assert_num_queries,
):
    recipe = Recipe(
        DummyNullFieldsModel,
        null_foreign_key=foreign_key(Recipe(DummyBlankFieldsModel)),
    )
    with (
        django_assert_num_queries(0),
        pytest.raises(AttributeError, match="null_foreign_key__missing"),
    ):
        recipe.make(_fill_optional=["null_foreign_key__missing"])


class TestForeignKey:
    def test_foreign_key_method_returns_a_recipe_foreign_key_object(self):
        number_recipe = Recipe(DummyNumbersModel, float_field=1.6)
        obj = foreign_key(number_recipe)
        assert isinstance(obj, RecipeForeignKey)

    def test_not_accept_other_type(self):
        with pytest.raises(TypeError) as c:
            foreign_key(2)
        exception = c.value
        assert str(exception) == "Not a recipe"

    @pytest.mark.django_db
    def test_load_from_other_module_recipe(self):
        dog = Recipe(Dog, owner=foreign_key("tests.generic.person")).make()
        assert dog.owner.name == "John Doe"

    def test_fail_load_invalid_recipe(self):
        with pytest.raises(AttributeError):
            foreign_key("tests.generic.nonexisting_recipe")

    @pytest.mark.django_db
    def test_do_not_create_related_model(self):
        """It should not create another object when passing the object as argument."""
        person = baker.make_recipe("tests.generic.person")
        assert Person.objects.count() == 1
        baker.make_recipe("tests.generic.dog", owner=person)
        assert Person.objects.count() == 1
        baker.prepare_recipe("tests.generic.dog", owner=person)
        assert Person.objects.count() == 1

    @pytest.mark.django_db
    def test_do_not_create_related_model_when_set_to_none(self):
        """Regression test for issue #26: overriding FK with None should not create phantom objects."""
        blank_recipe = Recipe(DummyBlankFieldsModel)
        nullable_recipe = Recipe(
            DummyNullFieldsModel,
            null_foreign_key=foreign_key(blank_recipe),
        )

        assert DummyBlankFieldsModel.objects.count() == 0
        obj = nullable_recipe.make(null_foreign_key=None)
        assert obj.null_foreign_key is None
        assert DummyBlankFieldsModel.objects.count() == 0

    @pytest.mark.django_db
    def test_do_query_lookup_for_recipes_make_method(self):
        """It should not create another object when using query lookup syntax."""
        dog = baker.make_recipe("tests.generic.dog", owner__name="James")
        assert Person.objects.count() == 1
        assert dog.owner.name == "James"

    def test_do_query_lookup_for_recipes_prepare_method(self):
        """It should not create another object when using query lookup syntax."""
        dog = baker.prepare_recipe("tests.generic.dog", owner__name="James")
        assert dog.owner.name == "James"

    @pytest.mark.django_db
    def test_do_query_lookup_empty_recipes(self):
        """It should not create another object when using query lookup syntax."""
        dog_recipe = Recipe(Dog)
        dog = dog_recipe.make(owner__name="James")
        assert Person.objects.count() == 1
        assert dog.owner.name == "James"

        dog = dog_recipe.prepare(owner__name="Zezin")
        assert Person.objects.count() == 1
        assert dog.owner.name == "Zezin"

    @pytest.mark.django_db
    def test_related_models_recipes(self):
        lady = baker.make_recipe("tests.generic.dog_lady")
        assert lady.dog_set.count() == 2
        assert lady.dog_set.all()[0].breed == "Pug"
        assert lady.dog_set.all()[1].breed == "Basset"

    @pytest.mark.django_db
    def test_related_fk_does_not_create_duplicate_parent(self):
        """Regression test for issue #397.

        When using related() with FK, the parent should be reused,
        not duplicated by the child recipe's foreign_key().
        """
        lady = baker.make_recipe("tests.generic.dog_lady")
        assert Person.objects.count() == 1
        assert lady.dog_set.count() == 2
        for dog in lady.dog_set.all():
            assert dog.owner == lady

    @pytest.mark.django_db
    def test_related_models_recipes_make_mutiple(self):
        ladies = baker.make_recipe("tests.generic.dog_lady", _quantity=2)
        assert ladies[0].dog_set.count() == 2
        assert ladies[1].dog_set.count() == 2

    @pytest.mark.django_db
    def test_nullable_related(self):
        nullable = baker.make_recipe("tests.generic.nullable_related")
        assert nullable.dummynullfieldsmodel_set.count() == 1

    @pytest.mark.django_db
    def test_chained_related(self):
        movie = baker.make_recipe("tests.generic.movie_with_cast")
        assert movie.cast_members.count() == 2

    @pytest.mark.django_db
    def test_one_to_one_relationship(self):
        lonely_people = baker.make_recipe("tests.generic.lonely_person", _quantity=2)
        friend_ids = {x.only_friend.id for x in lonely_people}
        assert len(friend_ids) == 2


class TestReverseOneToOneRecipes:
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("quantity", "bulk_create", "one_to_one"),
        [(None, False, False), (2, False, False), (2, True, True)],
    )
    def test_make_reuses_parent(self, bulk_create, quantity, one_to_one):
        details = Recipe(
            ProfileDetails,
            profile=foreign_key(Recipe(Profile)),
            name="Alice",
        )
        recipe = Recipe("generic.Profile", details=foreign_key(details, one_to_one))

        result = recipe.make(_quantity=quantity, _bulk_create=bulk_create)

        profiles = result if quantity else [result]
        assert Profile.objects.count() == len(profiles)
        assert ProfileDetails.objects.count() == len(profiles)
        assert User.objects.count() == len(profiles)
        for profile in profiles:
            profile.refresh_from_db()
            assert profile.details.profile_id == profile.pk
            assert profile.details.name == "Alice"

    def test_prepare_builds_distinct_relations_without_queries(self):
        details = Recipe(ProfileDetails, profile=foreign_key(Recipe(Profile)))
        recipe = Recipe(Profile, details=foreign_key(details))

        profiles = recipe.prepare(_quantity=2)

        assert profiles[0].details is not profiles[1].details
        for profile in profiles:
            assert profile.pk is None
            assert profile.details.pk is None
            assert profile.details.profile is profile
            assert profile.details.user.pk is None

    @pytest.mark.django_db
    def test_prepare_save_related_keeps_reverse_child_unsaved(self):
        details = Recipe(
            ProfileDetails,
            _bulk_create=False,
            _save_kwargs={"force_insert": True},
        )
        recipe = Recipe(Profile, details=foreign_key(details))

        profile = recipe.prepare(_save_related=True)

        assert profile.details.profile is profile
        assert profile.pk is None
        assert profile.details.pk is None
        assert profile.details.user.pk is not None
        assert not Profile.objects.exists()
        assert not ProfileDetails.objects.exists()
        assert User.objects.count() == 1

    @pytest.mark.django_db
    def test_quantity_from_recipe_defaults(self):
        recipe = Recipe(
            Profile,
            details=foreign_key(Recipe(ProfileDetails)),
            _quantity=2,
        )

        profiles = recipe.make()

        assert len(profiles) == 2
        assert Profile.objects.count() == 2
        assert ProfileDetails.objects.count() == 2
        assert profiles[0].details.pk != profiles[1].details.pk

    @pytest.mark.django_db
    def test_nested_override_does_not_change_recipe(self):
        details = Recipe(ProfileDetails, name="Alice")
        recipe = Recipe(Profile, details=foreign_key(details))

        overridden = recipe.make(details__name="Bob")
        original = recipe.make()

        overridden.refresh_from_db()
        original.refresh_from_db()
        assert overridden.details.name == "Bob"
        assert original.details.name == "Alice"
        assert Profile.objects.count() == 2
        assert ProfileDetails.objects.count() == 2

    @pytest.mark.django_db(databases=["default", settings.EXTRA_DB])
    @pytest.mark.parametrize("using", ["default", settings.EXTRA_DB])
    @pytest.mark.parametrize("bulk_create", [False, True])
    def test_quantity_advances_child_sequence(self, using, bulk_create):
        details = Recipe(ProfileDetails, name=seq("Name"))
        recipe = Recipe(Profile, details=foreign_key(details))

        profiles = recipe.make(_quantity=2, _bulk_create=bulk_create, _using=using)

        assert [profile.details.name for profile in profiles] == ["Name1", "Name2"]

    @pytest.mark.django_db
    def test_nested_override_preserves_child_sequence_state(self):
        details = Recipe(ProfileDetails, name=seq("Name"))
        recipe = Recipe(Profile, details=foreign_key(details))

        first = recipe.make(details__user__username="alice")
        assert first.details.name == "Name1"
        Profile.objects.all().delete()

        restarted = recipe.make(details__user__username="bob")
        following = recipe.make()

        assert restarted.details.name == "Name1"
        assert restarted.details.user.username == "bob"
        assert following.details.name == "Name2"

    @pytest.mark.django_db
    def test_explicit_override_skips_related_recipe(self):
        recipe = Recipe(Profile, details=foreign_key(Recipe(ProfileDetails)))

        recipe.make(details=None)

        assert Profile.objects.count() == 1
        assert not ProfileDetails.objects.exists()
        assert not User.objects.exists()

    @pytest.mark.django_db(databases=["default", settings.EXTRA_DB])
    def test_make_uses_selected_database(self):
        recipe = Recipe(Profile, details=foreign_key(Recipe(ProfileDetails)))

        profile = recipe.make(_using=settings.EXTRA_DB, _bulk_create=True)

        profile.refresh_from_db(using=settings.EXTRA_DB)
        assert profile.details.profile_id == profile.pk
        for model in (Profile, ProfileDetails, User):
            assert model.objects.using(settings.EXTRA_DB).count() == 1
            assert not model.objects.exists()

    @pytest.mark.django_db
    def test_full_clean_rolls_back_invalid_related_recipe(self):
        recipe = Recipe(
            Profile,
            email="valid@example.com",
            details=foreign_key(Recipe(ProfileDetails, name="")),
        )

        with pytest.raises(ValidationError) as exc:
            recipe.make(_full_clean=True)

        assert "name" in exc.value.message_dict
        for model in (Profile, ProfileDetails, User):
            assert not model.objects.exists()

    @pytest.mark.django_db(databases=["default", settings.EXTRA_DB])
    @pytest.mark.parametrize("bulk_create", [False, True])
    def test_invalid_child_rolls_back_on_routed_database(self, bulk_create):
        recipe = Recipe(
            Profile,
            email="valid@example.com",
            details=foreign_key(Recipe(ProfileDetails, name="")),
        )

        with (
            patch.object(router, "db_for_read", return_value=settings.EXTRA_DB),
            patch.object(router, "db_for_write", return_value=settings.EXTRA_DB),
            pytest.raises(ValidationError) as exc,
        ):
            recipe.make(_full_clean=True, _bulk_create=bulk_create)

        assert "name" in exc.value.message_dict
        for model in (Profile, ProfileDetails, User):
            for using in ("default", settings.EXTRA_DB):
                assert not model.objects.using(using).exists()

    @pytest.mark.django_db
    def test_parent_hooks_run_before_child_recipe(self):
        events = []
        save = Profile.save

        def save_parent(instance, **kwargs):
            events.append("save")
            save(instance, **kwargs)

        recipe = Recipe(
            Profile,
            details=foreign_key(
                Recipe(ProfileDetails, name=lambda: events.append("child") or "Alice")
            ),
        )

        with (
            patch.object(
                Profile,
                "clean",
                autospec=True,
                side_effect=lambda _: events.append("clean"),
            ),
            patch.object(Profile, "save", autospec=True, side_effect=save_parent),
        ):
            profile = recipe.make(_full_clean=True)

        assert events == ["clean", "save", "child"]
        assert profile.details.profile_id == profile.pk

    @pytest.mark.django_db
    def test_child_recipe_saves_many_to_many(self):
        extra = Recipe(ProfileDetailsExtra, friends=related(Recipe(User)))
        recipe = Recipe(ProfileDetails, extra=foreign_key(extra))

        details = recipe.make()

        details.refresh_from_db()
        assert details.extra.friends.count() == 1

    @pytest.mark.django_db
    def test_bulk_child_recipe_saves_nested_reverse_relation(self):
        details = Recipe(ProfileDetails, extra=foreign_key(Recipe(ProfileDetailsExtra)))
        recipe = Recipe(Profile, details=foreign_key(details))

        profile = recipe.make(_bulk_create=True)

        profile.refresh_from_db()
        assert profile.details.extra.pk is not None
        assert ProfileDetails.objects.count() == 1
        assert ProfileDetailsExtra.objects.count() == 1

    @pytest.mark.django_db
    def test_quantity_keeps_nested_one_to_one_objects_distinct(self):
        extra = Recipe(
            ProfileDetailsExtra, user=foreign_key(Recipe(User), one_to_one=True)
        )
        recipe = Recipe(ProfileDetails, extra=foreign_key(extra, one_to_one=True))

        details = recipe.make(_quantity=2)

        assert len({obj.extra.user_id for obj in details}) == 2
        assert ProfileDetailsExtra.objects.count() == 2

    @pytest.mark.django_db
    def test_child_recipe_keeps_make_options_and_saves_once(self):
        details = Recipe(
            ProfileDetails,
            _bulk_create=False,
            _save_kwargs={"force_insert": True},
        )
        recipe = Recipe(Profile, details=foreign_key(details))

        with patch.object(
            ProfileDetails, "save", autospec=True, side_effect=ProfileDetails.save
        ) as save:
            profile = recipe.make()

        save.assert_called_once_with(profile.details, force_insert=True)
        assert profile.details.profile_id == profile.pk


class TestM2MField:
    @pytest.mark.django_db
    def test_create_many_to_many(self):
        dog = baker.make_recipe("tests.generic.dog_with_friends")
        assert len(dog.friends_with.all()) == 2
        for friend in dog.friends_with.all():
            assert friend.breed == "Pug"
            assert friend.owner.name == "John Doe"

    @pytest.mark.django_db
    def test_create_nested(self):
        dog = baker.make_recipe("tests.generic.dog_with_more_friends")
        assert len(dog.friends_with.all()) == 1
        friend = dog.friends_with.all()[0]
        assert len(friend.friends_with.all()) == 2

    @pytest.mark.django_db
    def test_create_reverse_many_to_many_with_related(self):
        dog = baker.make_recipe("tests.generic.village_dog")
        assert len(dog.home_set.all()) == 3
        for home in dog.home_set.all():
            assert home.dogs.count() == 1
            assert home.dogs.first() == dog


class TestSequences:
    @pytest.mark.django_db
    def test_increment_for_strings(self):
        person = baker.make_recipe("tests.generic.serial_person")
        assert person.name == "joe1"
        person = baker.prepare_recipe("tests.generic.serial_person")
        assert person.name == "joe2"
        person = baker.make_recipe("tests.generic.serial_person")
        assert person.name == "joe3"

    @pytest.mark.django_db
    def test_increment_without_objects_manager(self):
        recipe = Recipe(NonStandardManager, name=seq("name"))
        assert recipe.make().name == "name1"
        assert recipe.make().name == "name2"

    @pytest.mark.django_db
    def test_increment_with_filtered_default_manager(self):
        recipe = Recipe(ModelWithFilteredManager, name=seq("name"))
        assert recipe.make().name == "name1"
        assert recipe.make().name == "name2"

    @pytest.mark.django_db
    def test_increment_for_fks(self):
        profiles = baker.make(Profile, _quantity=3)
        start_id = profiles[0].id
        seq_user = Recipe(User, username="name", profile_id=seq(start_id))
        user = seq_user.make()
        assert user.profile_id == start_id + 1
        user = seq_user.make()
        assert user.profile_id == start_id + 2

    @pytest.mark.django_db
    def test_increment_for_numbers(self):
        dummy = baker.make_recipe("tests.generic.serial_numbers")
        assert dummy.default_int_field == 11
        assert dummy.default_decimal_field == Decimal("21.1")
        assert dummy.default_float_field == 2.23
        dummy = baker.make_recipe("tests.generic.serial_numbers")
        assert dummy.default_int_field == 12
        assert dummy.default_decimal_field == Decimal("22.1")
        assert dummy.default_float_field == 3.23
        dummy = baker.prepare_recipe("tests.generic.serial_numbers")
        assert dummy.default_int_field == 13
        assert dummy.default_decimal_field == Decimal("23.1")
        assert dummy.default_float_field == 4.23

    @pytest.mark.django_db
    def test_numeric_sequence_restarts_when_table_is_empty(self):
        first = baker.make_recipe("tests.generic.serial_numbers")
        first.delete()
        restarted = baker.make_recipe("tests.generic.serial_numbers")
        assert restarted.default_int_field == first.default_int_field == 11
        assert (
            restarted.default_decimal_field
            == first.default_decimal_field
            == Decimal("21.1")
        )
        assert restarted.default_float_field == first.default_float_field == 2.23

    @pytest.mark.django_db
    def test_increment_by_timedelta(self):
        dummy = baker.make_recipe("tests.generic.serial_datetime")
        assert dummy.default_date_field == (TEST_TIME.date() + timedelta(days=1))
        assert dummy.default_date_time_field == tz_aware(TEST_TIME + timedelta(hours=3))
        assert dummy.default_time_field == (TEST_TIME + timedelta(seconds=15)).time()
        dummy = baker.make_recipe("tests.generic.serial_datetime")
        assert dummy.default_date_field == (TEST_TIME.date() + timedelta(days=2))
        assert dummy.default_date_time_field == tz_aware(TEST_TIME + timedelta(hours=6))
        assert dummy.default_time_field == (TEST_TIME + timedelta(seconds=30)).time()

    @pytest.mark.django_db
    def test_increment_by_timedelta_seq_combined_with_quantity(self):
        quantity = 5
        entries = baker.make_recipe("tests.generic.serial_datetime", _quantity=quantity)
        for i, e in enumerate(entries):
            index = i + 1
            assert e.default_date_field == (
                TEST_TIME.date() + timedelta(days=1 * index)
            )
            assert e.default_date_time_field == tz_aware(
                TEST_TIME + timedelta(hours=3 * index)
            )
            assert (
                e.default_time_field
                == (TEST_TIME + timedelta(seconds=15 * index)).time()
            )

    @pytest.mark.django_db
    def test_overriding_name_does_not_consume_sequence(self):
        recipe = Recipe(Person, name=seq("joe"))
        assert recipe.make().name == "joe1"
        assert recipe.make(name="tom").name == "tom"
        assert recipe.make().name == "joe2"
        assert recipe.prepare().name == "joe3"


class TestIterators:
    @pytest.mark.django_db
    def test_empty_iterator_exception(self):
        r = Recipe(DummyBlankFieldsModel, blank_char_field=iter(["a", "b"]))
        assert r.make().blank_char_field == "a"
        assert r.make().blank_char_field == "b"
        with pytest.raises(RecipeIteratorEmpty):
            r.make()

    @pytest.mark.django_db
    def test_only_iterators_not_iteratables_are_iterated(self):
        """Ensure we only iterate explicit iterators.

        Consider "iterable" vs "iterator":

        Something like a string is "iterable", but not an "iterator". We don't
        want to iterate "iterables", only explicit "iterators".

        """
        r = Recipe(
            DummyBlankFieldsModel, blank_text_field="not an iterator, so don't iterate!"
        )
        assert r.make().blank_text_field == "not an iterator, so don't iterate!"


class TestRecipeAutoNowFields:
    @pytest.mark.django_db
    def test_make_with_auto_now_using_datetime_seq(self):
        delta = timedelta(minutes=1)
        r = Recipe(
            ModelWithAutoNowFields,
            created=seq(
                tz_aware(TEST_TIME),
                increment_by=delta,
            ),
        )

        assert r.make().created == tz_aware(TEST_TIME + 1 * delta)
        assert r.make().created == tz_aware(TEST_TIME + 2 * delta)
