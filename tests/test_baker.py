import datetime
import itertools
from decimal import Decimal
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Manager, ManyToOneRel
from django.db.models.signals import m2m_changed, post_save, pre_save
from django.test import TestCase

import pytest

from model_bakery import baker, random_gen
from model_bakery.baker import BAKER_CONTENTTYPES, MAX_MANY_QUANTITY
from model_bakery.exceptions import (
    AmbiguousModelName,
    InvalidQuantityException,
    ModelNotFound,
    RecipeIteratorEmpty,
)
from model_bakery.recipe import Recipe, foreign_key
from model_bakery.timezone import tz_aware
from tests.generic import baker_recipes, models
from tests.generic.forms import DummyGenericIPAddressFieldForm


def test_import_seq_from_baker():
    """Test import seq method from baker module."""
    try:
        from model_bakery.baker import seq  # NoQA
    except ImportError:
        pytest.fail(f"{ImportError.__name__} raised")


class TestsModelFinder:
    def test_unicode_regression(self):
        obj = baker.prepare("generic.Person")
        assert isinstance(obj, models.Person)

    def test_model_class(self):
        obj = baker.prepare(models.Person)
        assert isinstance(obj, models.Person)

    def test_app_model_string(self):
        obj = baker.prepare("generic.Person")
        assert isinstance(obj, models.Person)

    def test_model_string(self):
        obj = baker.prepare("Person")
        assert isinstance(obj, models.Person)

    def test_raise_on_ambiguous_model_string(self):
        with pytest.raises(AmbiguousModelName):
            baker.prepare("Ambiguous")

    def test_raise_model_not_found(self):
        with pytest.raises(ModelNotFound):
            baker.Baker("non_existing.Model")

        with pytest.raises(ModelNotFound):
            baker.Baker("NonExistingModel")


class TestRecipeFinder:
    def test_from_app_module(self):
        obj = baker.prepare_recipe("generic.person")
        assert isinstance(obj, models.Person)
        assert obj.name == "John Doe"

    def test_full_path_from_app_module(self):
        obj = baker.prepare_recipe("tests.generic.person")
        assert isinstance(obj, models.Person)
        assert obj.name == "John Doe"

    def test_from_non_app_module(self):
        obj = baker.prepare_recipe("uninstalled.person")
        assert isinstance(obj, models.Person)
        assert obj.name == "Uninstalled"

    def test_full_path_from_non_app_module(self):
        obj = baker.prepare_recipe("tests.uninstalled.person")
        assert isinstance(obj, models.Person)
        assert obj.name == "Uninstalled"

    def test_raise_on_non_module_path(self):
        # Error trying to parse "app_name" + "recipe_name" from provided string
        with pytest.raises(ValueError):
            baker.prepare_recipe("person")


class TestsBakerCreatesSimpleModel:
    @pytest.mark.django_db
    def test_consider_real_django_fields_only(self):
        id_ = models.ModelWithImpostorField._meta.get_field("id")
        with patch.object(baker.Baker, "get_fields") as mock:
            f = Manager()
            f.name = "foo"
            mock.return_value = [id_, f]
            try:
                baker.make(models.ModelWithImpostorField)
            except TypeError:
                raise AssertionError("TypeError raised")

    @pytest.mark.django_db
    def test_make_should_create_one_object(self):
        person = baker.make(models.Person)
        assert isinstance(person, models.Person)

        # makes sure it is the person we created
        assert models.Person.objects.filter(id=person.id).exists()

    @pytest.mark.django_db
    def test_prepare_should_not_persist_one_object(self):
        person = baker.prepare(models.Person)
        assert isinstance(person, models.Person)

        # makes sure database is clean
        assert not models.Person.objects.all().exists()
        assert person.id is None

    @pytest.mark.django_db
    def test_non_abstract_model_creation(self):
        person = baker.make(
            models.NonAbstractPerson, name="bob", enjoy_jards_macale=False
        )
        assert isinstance(person, models.NonAbstractPerson)
        assert person.name == "bob"
        assert person.enjoy_jards_macale is False

    @pytest.mark.django_db
    def test_abstract_model_subclass_creation(self):
        instance = baker.make(models.SubclassOfAbstract)
        assert isinstance(instance, models.SubclassOfAbstract)
        assert isinstance(instance, models.AbstractModel)
        assert isinstance(instance.name, str)
        assert len(instance.name) == 30
        assert isinstance(instance.height, int)

    @pytest.mark.django_db
    def test_multiple_inheritance_creation(self):
        multiple = baker.make(models.DummyMultipleInheritanceModel)
        assert isinstance(multiple, models.DummyMultipleInheritanceModel)
        assert models.Person.objects.filter(id=multiple.id).exists()
        assert models.DummyDefaultFieldsModel.objects.filter(
            default_id=multiple.default_id
        ).exists()


class TestsBakerRepeatedCreatesSimpleModel(TestCase):
    @pytest.mark.django_db
    def test_make_should_create_objects_respecting_quantity_parameter(self):
        with self.assertNumQueries(5):
            baker.make(models.Person, _quantity=5)
        assert models.Person.objects.count() == 5

        with self.assertNumQueries(5):
            people = baker.make(models.Person, _quantity=5, name="George Washington")
            assert all(p.name == "George Washington" for p in people)

    @pytest.mark.django_db
    def test_make_quantity_respecting_bulk_create_parameter(self):
        query_count = 1
        with self.assertNumQueries(query_count):
            baker.make(models.Person, _quantity=5, _bulk_create=True)
        assert models.Person.objects.count() == 5

        with self.assertNumQueries(query_count):
            people = baker.make(
                models.Person, name="George Washington", _quantity=5, _bulk_create=True
            )
            assert all(p.name == "George Washington" for p in people)

        with self.assertNumQueries(query_count):
            baker.make(models.NonStandardManager, _quantity=3, _bulk_create=True)
            assert getattr(models.NonStandardManager, "objects", None) is None
            assert (
                models.NonStandardManager._base_manager
                == models.NonStandardManager.manager
            )
            assert (
                models.NonStandardManager._default_manager
                == models.NonStandardManager.manager
            )
        assert models.NonStandardManager.manager.count() == 3

    @pytest.mark.django_db
    def test_make_bulk_create_without_quantity(self):
        """Issue #462: _bulk_create=True without _quantity should use bulk_create."""
        with patch.object(
            models.Person._base_manager,
            "bulk_create",
            wraps=models.Person._base_manager.bulk_create,
        ) as mock_bulk:
            person = baker.make(models.Person, _bulk_create=True)
        mock_bulk.assert_called_once()
        assert isinstance(person, models.Person)
        assert person.pk is not None

    @pytest.mark.django_db
    def test_make_raises_correct_exception_if_invalid_quantity(self):
        with pytest.raises(InvalidQuantityException):
            baker.make(_model=models.Person, _quantity="hi")
        with pytest.raises(InvalidQuantityException):
            baker.make(_model=models.Person, _quantity=-1)
        with pytest.raises(InvalidQuantityException):
            baker.make(_model=models.Person, _quantity=0)

    def test_prepare_should_create_objects_respecting_quantity_parameter(self):
        people = baker.prepare(models.Person, _quantity=5)
        assert len(people) == 5
        assert all(not p.id for p in people)

        people = baker.prepare(models.Person, _quantity=5, name="George Washington")
        assert all(p.name == "George Washington" for p in people)

    def test_prepare_raises_correct_exception_if_invalid_quantity(self):
        with pytest.raises(InvalidQuantityException):
            baker.prepare(_model=models.Person, _quantity="hi")
        with pytest.raises(InvalidQuantityException):
            baker.prepare(_model=models.Person, _quantity=-1)
        with pytest.raises(InvalidQuantityException):
            baker.prepare(_model=models.Person, _quantity=0)

    @pytest.mark.django_db
    def test_accepts_generators_with_quantity(self):
        baker.make(
            models.Person,
            name=itertools.cycle(["a", "b", "c"]),
            id_document=itertools.cycle(["d1", "d2", "d3", "d4", "d5"]),
            _quantity=5,
        )
        assert models.Person.objects.count() == 5
        p1, p2, p3, p4, p5 = models.Person.objects.all().order_by("pk")
        assert p1.name == "a"
        assert p1.id_document == "d1"
        assert p2.name == "b"
        assert p2.id_document == "d2"
        assert p3.name == "c"
        assert p3.id_document == "d3"
        assert p4.name == "a"
        assert p4.id_document == "d4"
        assert p5.name == "b"
        assert p5.id_document == "d5"

    @pytest.mark.django_db
    def test_accepts_generators_with_quantity_for_unique_fields(self):
        baker.make(
            models.DummyUniqueIntegerFieldModel,
            value=itertools.cycle([1, 2, 3]),
            _quantity=3,
        )
        assert models.DummyUniqueIntegerFieldModel.objects.count() == 3
        num_1, num_2, num_3 = models.DummyUniqueIntegerFieldModel.objects.all()
        assert num_1.value == 1
        assert num_2.value == 2
        assert num_3.value == 3

    # skip if auth app is not installed
    @pytest.mark.skipif(
        not apps.is_installed("django.contrib.auth"),
        reason="Django auth app is not installed",
    )
    @pytest.mark.django_db
    def test_generators_work_with_user_model(self):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        baker.make(User, username=itertools.cycle(["a", "b", "c"]), _quantity=3)
        assert User.objects.count() == 3
        u1, u2, u3 = User.objects.all()
        assert u1.username == "a"
        assert u2.username == "b"
        assert u3.username == "c"


class TestBakerIteratorConsumption:
    @pytest.mark.django_db
    @pytest.mark.parametrize("bulk_create", [False, True])
    def test_quantity_consumes_scalar_and_fk_iterators_once_per_object(
        self, bulk_create
    ):
        owners = baker.make(models.Person, _quantity=3)
        owner_ids = iter(owner.pk for owner in owners)
        addresses = iter(["first", "second", "unused"])

        homes = baker.make(
            models.Home,
            _quantity=2,
            _bulk_create=bulk_create,
            owner_id=owner_ids,
            address=addresses,
        )

        assert [home.owner_id for home in homes] == [owner.pk for owner in owners[:2]]
        assert [home.address for home in homes] == ["first", "second"]
        assert next(owner_ids) == owners[2].pk
        assert next(addresses) == "unused"


class TestBakerPrepareSavingRelatedInstances:
    def test_default_behaviour_for_fk(self):
        dog = baker.prepare(models.Dog)

        assert dog.pk is None
        assert dog.owner is not None
        assert dog.owner.pk is None

    def test_access_reverse_fk_on_unsaved_instance(self):
        """Reverse FK and M2M access on unsaved instances raises ValueError."""
        dog = baker.prepare(models.Dog)

        with pytest.raises(ValueError):
            dog.owner.dog_set.all()

        with pytest.raises(ValueError):
            dog.friends_with.all()

    @pytest.mark.django_db
    def test_create_fk_instances(self):
        dog = baker.prepare(models.Dog, _save_related=True)

        assert dog.pk is None
        assert dog.owner.pk
        with pytest.raises(ValueError):
            assert dog.friends_with

    @pytest.mark.django_db
    def test_create_fk_instances_with_quantity(self):
        dog1, dog2 = baker.prepare(models.Dog, _save_related=True, _quantity=2)

        assert dog1.pk is None
        assert dog1.owner.pk
        with pytest.raises(ValueError):
            assert dog1.friends_with

        assert dog2.pk is None
        assert dog2.owner.pk
        with pytest.raises(ValueError):
            assert dog2.friends_with

    @pytest.mark.django_db
    def test_create_one_to_one(self):
        lonely_person = baker.prepare(models.LonelyPerson, _save_related=True)

        assert lonely_person.pk is None
        assert lonely_person.only_friend.pk

    @pytest.mark.django_db
    def test_recipe_prepare_model_with_one_to_one_and_save_related(self):
        lonely_person = baker_recipes.lonely_person.prepare(_save_related=True)

        assert lonely_person.pk is None
        assert lonely_person.only_friend.pk


class TestBakerCreatesAssociatedModels(TestCase):
    @pytest.mark.django_db
    def test_dependent_models_with_ForeignKey(self):
        dog = baker.make(models.Dog)
        assert isinstance(dog.owner, models.Person)

    @pytest.mark.django_db
    def test_foreign_key_on_parent_should_create_one_object(self):
        person_count = models.Person.objects.count()
        baker.make(models.GuardDog)
        assert models.Person.objects.count() == person_count + 1

    @pytest.mark.django_db
    def test_foreign_key_on_parent_is_not_created(self):
        """Foreign key on parent doesn't get created using owner."""
        owner = baker.make(models.Person)
        person_count = models.Person.objects.count()
        dog = baker.make(models.GuardDog, owner=owner)
        assert models.Person.objects.count() == person_count
        assert dog.owner == owner

    @pytest.mark.django_db
    def test_foreign_key_on_parent_id_is_not_created(self):
        """Foreign key on parent doesn't get created using owner_id."""
        owner = baker.make(models.Person)
        person_count = models.Person.objects.count()
        dog = baker.make(models.GuardDog, owner_id=owner.id)
        assert models.Person.objects.count() == person_count
        assert models.GuardDog.objects.get(pk=dog.pk).owner == owner

    @pytest.mark.django_db
    def test_auto_now_add_on_parent_should_work(self):
        person_count = models.Person.objects.count()
        dog = baker.make(models.GuardDog)
        assert models.Person.objects.count() == person_count + 1
        assert dog.created

    @pytest.mark.django_db
    def test_attrs_on_related_model_through_parent(self):
        baker.make(models.GuardDog, owner__name="john")
        for person in models.Person.objects.all():
            assert person.name == "john"

    @pytest.mark.django_db
    def test_access_related_name_of_m2m(self):
        try:
            baker.make(models.Person, classroom_set=[baker.make(models.Classroom)])
        except TypeError:
            raise AssertionError("type error raised")

    @pytest.mark.django_db
    def test_save_object_instances_when_handling_one_to_many_relations(self):
        owner = baker.make(models.Person)
        dogs_set = baker.prepare(
            models.Dog,
            owner=owner,
            _quantity=2,
        )

        assert models.Dog.objects.count() == 0  # ensure there are no dogs in our db
        home = baker.make(
            models.Home,
            owner=owner,
            dogs=dogs_set,
        )
        assert home.dogs.count() == 2
        assert models.Dog.objects.count() == 2  # dogs in dogs_set were created

    @pytest.mark.django_db
    def test_prepare_fk(self):
        dog = baker.prepare(models.Dog)
        assert isinstance(dog, models.Dog)
        assert isinstance(dog.owner, models.Person)

        assert models.Person.objects.all().count() == 0
        assert models.Dog.objects.all().count() == 0

    @pytest.mark.django_db
    def test_create_one_to_one(self):
        lonely_person = baker.make(models.LonelyPerson)

        assert models.LonelyPerson.objects.all().count() == 1
        assert isinstance(lonely_person.only_friend, models.Person)
        assert models.Person.objects.all().count() == 1

    @pytest.mark.django_db
    def test_create_multiple_one_to_one(self):
        baker.make(models.LonelyPerson, _quantity=5)
        assert models.LonelyPerson.objects.all().count() == 5
        assert models.Person.objects.all().count() == 5

    @pytest.mark.django_db
    def test_bulk_create_multiple_one_to_one(self):
        query_count = 2 if connection.features.can_return_rows_from_bulk_insert else 6
        with self.assertNumQueries(query_count):
            baker.make(models.LonelyPerson, _quantity=5, _bulk_create=True)

        assert models.LonelyPerson.objects.all().count() == 5
        assert models.Person.objects.all().count() == 5

    @pytest.mark.django_db
    def test_chaining_bulk_create_reduces_query_count(self):
        query_count = 3
        with self.assertNumQueries(query_count):
            baker.make(models.Person, _quantity=5, _bulk_create=True)
            person_iter = models.Person.objects.all().iterator()
            baker.make(
                models.LonelyPerson,
                only_friend=person_iter,
                _quantity=5,
                _bulk_create=True,
            )
            # 2 bulk create and 1 select on Person

        assert models.LonelyPerson.objects.all().count() == 5
        assert models.Person.objects.all().count() == 5

    @pytest.mark.django_db
    def test_bulk_create_multiple_fk(self):
        query_count = 2 if connection.features.can_return_rows_from_bulk_insert else 6
        with self.assertNumQueries(query_count):
            baker.make(models.PaymentBill, _quantity=5, _bulk_create=True)

        assert models.PaymentBill.objects.all().count() == 5
        assert models.User.objects.all().count() == 5

    @pytest.mark.django_db
    def test_bulk_create_saves_fks_individually_without_returned_pks(self):
        with (
            patch.object(
                type(connection.features), "can_return_rows_from_bulk_insert", False
            ),
            self.assertNumQueries(3),
        ):
            baker.make(models.PaymentBill, _quantity=2, _bulk_create=True)

        assert models.PaymentBill.objects.values("user_id").distinct().count() == 2

    @pytest.mark.django_db
    def test_bulk_create_shared_unsaved_fk_is_inserted_once(self):
        user = baker.prepare(models.User)
        bills = baker.make(
            models.PaymentBill, user=user, _quantity=3, _bulk_create=True
        )

        assert models.User.objects.count() == 1
        assert {bill.user_id for bill in bills} == {user.pk}

    @pytest.mark.django_db
    def test_bulk_create_saves_loaded_fk_with_cleared_pk(self):
        user = baker.make(models.User)
        user.pk = None
        user.username = "copy"

        bill = baker.make(models.PaymentBill, user=user, _bulk_create=True)

        assert models.User.objects.count() == 2
        assert bill.user_id == user.pk

    @pytest.mark.django_db
    def test_bulk_create_skips_saved_fk_with_zero_pk_and_its_dependencies(self):
        user = baker.make(models.User, pk=0)
        user.profile = baker.prepare(models.Profile)

        bill = baker.make(models.PaymentBill, user=user, _bulk_create=True)

        assert bill.user_id == 0
        assert models.User.objects.count() == 1
        assert not models.Profile.objects.exists()

    @pytest.mark.django_db
    def test_bulk_create_updates_prepared_fk_with_zero_pk_in_mixed_batch(self):
        baker.make(models.User, pk=0, username="original")
        updated = baker.prepare(models.User, pk=0, username="updated")
        new = baker.prepare(models.User)

        bills = baker.make(
            models.PaymentBill,
            user=iter([updated, new]),
            _quantity=2,
            _bulk_create=True,
        )

        assert [bill.user_id for bill in bills] == [0, new.pk]
        assert models.User.objects.count() == 2
        assert models.User.objects.get(pk=0).username == "updated"

    @pytest.mark.django_db
    def test_bulk_create_saves_fk_one_by_one_when_save_signals_are_connected(self):
        saved = []

        def receiver(sender, instance, created, **kwargs):
            saved.append(instance.pk)

        post_save.connect(receiver, sender=models.User)
        try:
            baker.make(models.PaymentBill, _quantity=3, _bulk_create=True)
        finally:
            post_save.disconnect(receiver, sender=models.User)

        assert len(saved) == 3
        assert models.User.objects.count() == 3

    @pytest.mark.django_db
    def test_bulk_create_self_referencing_fk_chain(self):
        root = baker.prepare(models.Category, parent=None)
        child = baker.prepare(models.Category, parent=root)
        categories = baker.make(
            models.Category, parent=iter([child, root]), _quantity=2, _bulk_create=True
        )

        assert models.Category.objects.count() == 4
        assert categories[0].parent.parent == root

    @pytest.mark.django_db
    def test_bulk_create_fk_to_model_with_order_with_respect_to(self):
        baker.make(models.DogWalk, _quantity=2, _bulk_create=True)

        assert list(models.Dog.objects.values_list("_order", flat=True)) == [0, 0]

    @pytest.mark.django_db
    def test_create_many_to_many_if_flagged(self):
        store = baker.make(models.Store, make_m2m=True)
        assert store.employees.count() == 5
        assert store.customers.count() == 5

    @pytest.mark.django_db
    def test_regression_many_to_many_field_is_accepted_as_kwargs(self):
        employees = baker.make(models.Person, _quantity=3)
        customers = baker.make(models.Person, _quantity=3)

        store = baker.make(models.Store, employees=employees, customers=customers)

        assert store.employees.count() == 3
        assert store.customers.count() == 3
        assert models.Person.objects.count() == 6

    @pytest.mark.django_db
    def test_bulk_create_with_m2m(self):
        """Regression test for issue #477."""
        employees = baker.make(models.Person, _quantity=3)
        stores = baker.make(
            models.Store, employees=employees, _quantity=2, _bulk_create=True
        )

        assert models.Store.objects.count() == 2
        assert stores[0].employees.count() == 3
        assert stores[1].employees.count() == 3

    @pytest.mark.django_db
    def test_bulk_create_with_m2m_through_model(self):
        """Regression test for issue #477 - custom through model."""
        students = baker.make(models.Person, _quantity=3)
        schools = baker.make(
            models.School, students=students, _quantity=2, _bulk_create=True
        )

        assert models.School.objects.count() == 2
        assert schools[0].students.count() == 3
        assert schools[1].students.count() == 3
        assert models.SchoolEnrollment.objects.count() == 6

    @pytest.mark.django_db
    def test_create_many_to_many_with_iter(self):
        students = baker.make(models.Person, _quantity=3)
        classrooms = baker.make(models.Classroom, _quantity=3, students=iter(students))

        assert classrooms[0].students.count() == 1
        assert classrooms[0].students.first() == students[0]
        assert classrooms[1].students.count() == 1
        assert classrooms[1].students.first() == students[1]
        assert classrooms[2].students.count() == 1
        assert classrooms[2].students.first() == students[2]

    @pytest.mark.django_db
    def test_create_many_to_many_with_unsaved_iter(self):
        students = baker.prepare(models.Person, _quantity=3)
        classrooms = baker.make(models.Classroom, _quantity=3, students=iter(students))

        assert students[0].pk is not None
        assert students[1].pk is not None
        assert students[2].pk is not None

        assert classrooms[0].students.count() == 1
        assert classrooms[0].students.first() == students[0]
        assert classrooms[1].students.count() == 1
        assert classrooms[1].students.first() == students[1]
        assert classrooms[2].students.count() == 1
        assert classrooms[2].students.first() == students[2]

    @pytest.mark.django_db
    def test_create_many_to_many_with_through_and_iter(self):
        students = baker.make(models.Person, _quantity=3)
        schools = baker.make(
            models.School,
            _quantity=3,
            students=iter(students),
        )

        assert schools[0].students.count() == 1
        assert schools[0].students.first() == students[0]
        assert schools[1].students.count() == 1
        assert schools[1].students.first() == students[1]
        assert schools[2].students.count() == 1
        assert schools[2].students.first() == students[2]

    @pytest.mark.django_db
    def test_create_many_to_many_with_set_default_quantity(self):
        store = baker.make(models.Store, make_m2m=True)
        assert store.employees.count() == baker.MAX_MANY_QUANTITY
        assert store.customers.count() == baker.MAX_MANY_QUANTITY

    @pytest.mark.django_db
    def test_create_many_to_many_with_through_option(self):
        # School student's attr is a m2m relationship with a model through
        school = baker.make(models.School, make_m2m=True)
        assert models.School.objects.count() == 1
        assert school.students.count() == baker.MAX_MANY_QUANTITY
        assert models.SchoolEnrollment.objects.count() == baker.MAX_MANY_QUANTITY
        assert models.Person.objects.count() == baker.MAX_MANY_QUANTITY

    @pytest.mark.django_db
    def test_does_not_create_many_to_many_as_default(self):
        store = baker.make(models.Store)
        assert store.employees.count() == 0
        assert store.customers.count() == 0

    @pytest.mark.django_db
    def test_does_not_create_nullable_many_to_many_for_relations(self):
        classroom = baker.make(models.Classroom, make_m2m=False)
        assert classroom.students.count() == 0

    @pytest.mark.django_db
    def test_nullable_many_to_many_is_not_created_even_if_flagged(self):
        classroom = baker.make(models.Classroom, make_m2m=True)
        assert classroom.students.count() == 0

    @pytest.mark.django_db
    def test_m2m_changed_signal_is_fired(self):
        signal_fired = []

        def on_m2m_changed(*args, **kwargs):
            signal_fired.append(True)

        m2m_changed.connect(on_m2m_changed, dispatch_uid="test_m2m_changed")
        try:
            baker.make(models.Store, make_m2m=True)
            assert signal_fired
        finally:
            m2m_changed.disconnect(on_m2m_changed, dispatch_uid="test_m2m_changed")

    @pytest.mark.django_db
    def test_simple_creating_person_with_parameters(self):
        kid = baker.make(models.Person, enjoy_jards_macale=True, age=10, name="Mike")
        assert kid.age == 10
        assert kid.enjoy_jards_macale is True
        assert kid.name == "Mike"

    @pytest.mark.django_db
    def test_creating_person_from_factory_using_parameters(self):
        person_baker_ = baker.Baker(models.Person)
        person = person_baker_.make(
            enjoy_jards_macale=False, age=20, gender="M", name="John"
        )
        assert person.age == 20
        assert person.enjoy_jards_macale is False
        assert person.name == "John"
        assert person.gender == "M"

    @pytest.mark.django_db
    def test_ForeignKey_model_field_population(self):
        dog = baker.make(models.Dog, breed="X1", owner__name="Bob")
        assert dog.breed == "X1"
        assert dog.owner.name == "Bob"

    @pytest.mark.django_db
    def test_ForeignKey_model_field_population_should_work_with_prepare(self):
        dog = baker.prepare(models.Dog, breed="X1", owner__name="Bob")
        assert dog.breed == "X1"
        assert dog.owner.name == "Bob"

    @pytest.mark.django_db
    def test_ForeignKey_model_field_population_for_not_required_fk(self):
        user = baker.make(models.User, profile__email="a@b.com")
        assert user.profile.email == "a@b.com"

    @pytest.mark.django_db
    def test_does_not_creates_null_ForeignKey(self):
        user = baker.make(models.User)
        assert not user.profile

    @pytest.mark.django_db
    def test_passing_m2m_value(self):
        store = baker.make(models.Store, customers=[baker.make(models.Person)])
        assert store.customers.count() == 1

    @pytest.mark.django_db
    def test_ensure_recursive_ForeignKey_population(self):
        bill = baker.make(models.PaymentBill, user__profile__email="a@b.com")
        assert bill.user.profile.email == "a@b.com"

    @pytest.mark.django_db
    def test_field_lookup_for_m2m_relationship(self):
        store = baker.make(models.Store, suppliers__gender="M")
        suppliers = store.suppliers.all()
        assert suppliers
        for supplier in suppliers:
            assert supplier.gender == "M"

    @pytest.mark.django_db
    def test_field_lookup_for_one_to_one_relationship(self):
        lonely_person = baker.make(models.LonelyPerson, only_friend__name="Bob")
        assert lonely_person.only_friend.name == "Bob"

    @pytest.mark.django_db
    def test_allow_create_fk_related_model(self):
        try:
            person = baker.make(
                models.Person, dog_set=[baker.make(models.Dog), baker.make(models.Dog)]
            )
        except TypeError:
            raise AssertionError("type error raised")

        assert person.dog_set.count() == 2

    @pytest.mark.django_db
    def test_field_lookup_for_related_field(self):
        person = baker.make(
            models.Person,
            one_related__name="Foo",
            fk_related__name="Bar",
        )

        assert person.pk
        assert person.one_related.pk
        assert person.fk_related.count() == 1
        assert person.one_related.name == "Foo"
        assert person.fk_related.get().name == "Bar"

    @pytest.mark.django_db
    def test_field_lookup_for_related_field_does_not_work_with_prepare(self):
        person = baker.prepare(
            models.Person,
            one_related__name="Foo",
            fk_related__name="Bar",
        )

        assert not person.pk
        assert models.RelatedNamesModel.objects.count() == 0

    @pytest.mark.django_db
    def test_ensure_reverse_fk_for_many_to_one_is_working(self):
        """This is a regression test to make sure issue 291 is fixed."""
        fk1, fk2 = baker.prepare(
            models.Issue291Model3, fk_model_2=None, name="custom name", _quantity=2
        )
        obj = baker.make(
            models.Issue291Model2,
            m2m_model_1=[baker.make(models.Issue291Model1)],
            bazs=[fk1, fk2],
        )

        assert obj.bazs.count() == 2
        related_1, related_2 = obj.bazs.all()
        assert related_1.name == "custom name"
        assert related_2.name == "custom name"


class TestReverseOneToOne:
    @pytest.mark.django_db
    def test_make_preserves_save_hook_on_reverse_dependency(self):
        details = baker.prepare(models.ProfileDetails)
        user = details.user

        with patch.object(user, "save", wraps=user.save) as save:
            baker.make(models.Profile, details=details)

        save.assert_called_once()

    @pytest.mark.django_db
    def test_reverse_one_to_one_is_persisted(self):
        """Regression test for issue #473.

        Reverse OneToOne relations passed as kwargs must be saved to the DB,
        not just exist in memory on the created instance.
        """
        placeholder = baker.make(models.Person)
        related = baker.make(models.RelatedNamesModel, one_to_one=placeholder)

        person = baker.make(models.Person, one_related=related)

        related.refresh_from_db()
        assert related.one_to_one == person
        assert models.RelatedNamesModel.objects.filter(one_to_one=person).exists()

    def test_prepare_preserves_reverse_one_to_one(self):
        related = models.RelatedNamesModel()

        person = baker.prepare(models.Person, one_related=related)

        assert person.one_related is related
        assert related.one_to_one is person

    @pytest.mark.django_db
    def test_prepare_keeps_saved_relation_unchanged(self):
        placeholder = baker.make(models.Person)
        related = baker.make(models.RelatedNamesModel, one_to_one=placeholder)

        person = baker.prepare(models.Person, one_related=related)

        assert person.pk is None
        assert person.one_related is related
        assert related.one_to_one is person
        related.refresh_from_db()
        assert related.one_to_one == placeholder

    @pytest.mark.django_db(databases=["default", settings.EXTRA_DB])
    def test_reverse_one_to_one_respects_using_kwarg(self):
        """Reverse OneToOne handler must save related object to the correct DB."""
        placeholder = baker.make(models.Person, _using=settings.EXTRA_DB)
        related = baker.make(
            models.RelatedNamesModel,
            one_to_one=placeholder,
            _using=settings.EXTRA_DB,
        )
        person = baker.make(
            models.Person, one_related=related, _using=settings.EXTRA_DB
        )
        related.refresh_from_db(using=settings.EXTRA_DB)
        assert related.one_to_one == person
        assert (
            models.RelatedNamesModel.objects.using(settings.EXTRA_DB)
            .filter(one_to_one=person)
            .exists()
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize("bulk_create", [False, True])
    def test_iterator_is_persisted(self, bulk_create):
        related = baker.make(models.RelatedNamesModel, _quantity=2)

        people = baker.make(
            models.Person,
            one_related=iter(related),
            _quantity=2,
            _bulk_create=bulk_create,
        )

        for person, relation in zip(people, related, strict=True):
            assert person.one_related is relation
            relation.refresh_from_db()
            person.refresh_from_db()
            assert relation.one_to_one == person
            assert person.one_related == relation

    @pytest.mark.django_db
    def test_bulk_create_resolves_callable_once(self):
        related = baker.make(models.RelatedNamesModel)
        values = iter([related])

        person = baker.make(
            models.Person, one_related=lambda: next(values), _bulk_create=True
        )

        related.refresh_from_db()
        assert related.one_to_one == person

    @pytest.mark.django_db
    def test_bulk_create_relinks_existing_related_object(self):
        related = baker.make(models.RelatedNamesModel)

        person = baker.make(models.Person, one_related=related, _bulk_create=True)

        related.refresh_from_db()
        person.refresh_from_db()
        assert related.one_to_one == person
        assert person.one_related == related

    @pytest.mark.django_db
    def test_bulk_create_saves_prepared_object_with_unsaved_dependencies(self):
        related = baker.prepare(models.RelatedNamesModel)
        assert related.pk is None
        assert related.foreign_key.pk is None

        person = baker.make(models.Person, one_related=related, _bulk_create=True)

        related.refresh_from_db()
        person.refresh_from_db()
        assert related.one_to_one == person
        assert person.one_related == related
        assert models.Person.objects.filter(pk=related.foreign_key_id).exists()

    @pytest.mark.django_db
    @pytest.mark.parametrize("bulk_create", [False, True])
    def test_full_clean_rolls_back_invalid_reverse_object(self, bulk_create):
        details = baker.prepare(models.ProfileDetails, name="")

        with pytest.raises(ValidationError) as exc:
            baker.make(
                models.Profile,
                details=details,
                _bulk_create=bulk_create,
                _full_clean=True,
            )

        assert "name" in exc.value.message_dict
        assert not models.Profile.objects.exists()
        assert not models.User.objects.exists()
        assert not models.ProfileDetails.objects.exists()

    @pytest.mark.django_db
    def test_full_clean_validates_unsaved_reverse_dependencies(self):
        details = baker.prepare(
            models.ProfileDetails, user__profile__email="not-an-email"
        )

        with pytest.raises(ValidationError) as exc:
            baker.make(
                models.Profile, details=details, _bulk_create=True, _full_clean=True
            )

        assert "email" in exc.value.message_dict
        assert not models.Profile.objects.exists()
        assert not models.User.objects.exists()
        assert not models.ProfileDetails.objects.exists()

    @pytest.mark.django_db
    @pytest.mark.parametrize("bulk_create", [False, True])
    def test_rolls_back_reverse_save_failure(self, bulk_create):
        details = baker.prepare(models.ProfileDetails)

        with (
            patch.object(details, "save", side_effect=RuntimeError("save failed")),
            pytest.raises(RuntimeError, match="save failed"),
        ):
            baker.make(models.Profile, details=details, _bulk_create=bulk_create)

        assert not models.Profile.objects.exists()
        assert not models.User.objects.exists()
        assert not models.ProfileDetails.objects.exists()

    @pytest.mark.django_db
    def test_full_clean_does_not_validate_saved_reverse_object(self):
        details = baker.make(models.ProfileDetails, name="")

        profile = baker.make(
            models.Profile, details=details, _bulk_create=True, _full_clean=True
        )

        details.refresh_from_db()
        assert details.profile == profile
        assert details.name == ""

    @pytest.mark.django_db(databases=["default", settings.EXTRA_DB])
    def test_full_clean_saves_reverse_dependencies_on_selected_database(self):
        details = baker.prepare(
            models.ProfileDetails,
            user__profile__email="valid@example.com",
            _using=settings.EXTRA_DB,
        )

        profile = baker.make(
            models.Profile,
            details=details,
            _bulk_create=True,
            _full_clean=True,
            _using=settings.EXTRA_DB,
        )

        details.refresh_from_db(using=settings.EXTRA_DB)
        assert details.profile == profile
        assert details.user.profile.email == "valid@example.com"
        assert models.Profile.objects.using(settings.EXTRA_DB).count() == 2
        assert models.User.objects.using(settings.EXTRA_DB).count() == 1
        assert not models.Profile.objects.exists()
        assert not models.User.objects.exists()
        assert not models.ProfileDetails.objects.exists()

    @pytest.mark.django_db
    def test_bulk_create_recipe_with_quantity(self):
        recipe = Recipe(
            models.Person,
            one_related=foreign_key(Recipe(models.RelatedNamesModel), one_to_one=True),
        )

        people = recipe.make(_quantity=2, _bulk_create=True)

        for person in people:
            person.refresh_from_db()
            assert person.one_related.one_to_one == person
        assert people[0].one_related.pk != people[1].one_related.pk

    def test_prepare_preserves_iterator_relations_without_queries(self):
        related = [models.RelatedNamesModel(), models.RelatedNamesModel()]

        people = baker.prepare(models.Person, one_related=iter(related), _quantity=2)

        for person, relation in zip(people, related, strict=True):
            assert person.pk is None
            assert relation.pk is None
            assert person.one_related is relation
            assert relation.one_to_one is person

    def test_empty_iterator_raises_recipe_error(self):
        with pytest.raises(RecipeIteratorEmpty, match="one_related iterator is empty"):
            baker.prepare(models.Person, one_related=iter(()))

    @pytest.mark.django_db
    def test_bulk_create_accepts_absent_relation(self):
        person = baker.make(models.Person, one_related=None, _bulk_create=True)

        person.refresh_from_db()
        assert not models.RelatedNamesModel.objects.filter(one_to_one=person).exists()


class TestHandlingUnsupportedModels:
    @pytest.mark.django_db
    def test_unsupported_model_raises_an_explanatory_exception(self):
        try:
            baker.make(models.UnsupportedModel)
            raise AssertionError("Should have raised a TypeError")
        except TypeError as e:
            assert "not supported" in repr(e)
            assert "field unsupported_field" in repr(e)


@pytest.mark.skipif(
    not BAKER_CONTENTTYPES, reason="Django contenttypes framework is not installed"
)
class TestHandlingModelsWithGenericRelationFields:
    @pytest.mark.django_db
    def test_create_model_with_generic_relation(self):
        dummy = baker.make(models.DummyGenericRelationModel)
        assert isinstance(dummy, models.DummyGenericRelationModel)


@pytest.mark.skipif(
    not BAKER_CONTENTTYPES, reason="Django contenttypes framework is not installed"
)
class TestHandlingContentTypeField:
    @pytest.mark.django_db
    def test_create_model_with_contenttype_field(self):
        from django.contrib.contenttypes.models import ContentType

        dummy = baker.make(models.DummyGenericForeignKeyModel)
        assert isinstance(dummy, models.DummyGenericForeignKeyModel)
        assert isinstance(dummy.content_type, ContentType)

    @pytest.mark.django_db
    def test_create_model_with_contenttype_with_content_object(self):
        """Test creating model with contenttype field and populating that field by function."""
        from django.contrib.contenttypes.models import ContentType

        def get_dummy_key():
            return baker.make("Person")

        dummy = baker.make(
            models.DummyGenericForeignKeyModel, content_object=get_dummy_key
        )
        assert isinstance(dummy, models.DummyGenericForeignKeyModel)
        assert isinstance(dummy.content_type, ContentType)
        assert isinstance(dummy.content_object, models.Person)

    @pytest.mark.django_db
    def test_create_model_with_contenttype_field_and_proxy_model_respecting_generic_fK_config(
        self,
    ):
        from django.contrib.contenttypes.models import ContentType

        proxy_person = baker.make(models.ProxyToPersonModel, name="John Doe")
        dummy = baker.make(
            models.DummyGenericForeignKeyModel,
            content_object=proxy_person,
            proxy_content_object=proxy_person,
        )
        dummy.refresh_from_db()
        assert isinstance(dummy, models.DummyGenericForeignKeyModel)
        assert isinstance(dummy.content_type, ContentType)
        assert isinstance(dummy.content_object, models.Person)
        assert dummy.content_object.name == "John Doe"
        assert isinstance(dummy.proxy_content_type, ContentType)
        assert isinstance(dummy.proxy_content_object, models.ProxyToPersonModel)
        assert dummy.proxy_content_object.name == "John Doe"


@pytest.mark.skipif(
    not BAKER_CONTENTTYPES, reason="Django contenttypes framework is not installed"
)
class TestHandlingContentTypeFieldNoQueries:
    def test_create_model_with_contenttype_field(self):
        from django.contrib.contenttypes.models import ContentType

        # Clear ContentType's internal cache so that it *will* try to connect to
        # the database to fetch the corresponding ContentType model for
        # a randomly chosen model.
        ContentType.objects.clear_cache()

        with pytest.warns(
            UserWarning,
            match="Database access disabled, returning ContentType raw instance",
        ):
            dummy = baker.prepare(models.DummyGenericForeignKeyModel)
        assert isinstance(dummy, models.DummyGenericForeignKeyModel)
        assert isinstance(dummy.content_type, ContentType)


class TestClassifyAttrs(TestCase):
    """``Baker._classify_attrs`` partitions attrs without touching the database.

    It inspects the model's field descriptors to route reverse-FK, auto-now and
    GFK entries, and is asserted DB-free via ``assertNumQueries(0)``.
    """

    def test_plain_fields_are_left_untouched(self):
        b = baker.Baker(models.Person)
        attrs = {"name": "foo"}
        with self.assertNumQueries(0):
            (
                one_to_many,
                reverse_one_to_one,
                auto_now,
                gfks,
            ) = b._classify_attrs(attrs)
        assert attrs == {"name": "foo"}
        assert one_to_many == {}
        assert reverse_one_to_one == {}
        assert auto_now == {}
        assert gfks == {}

    def test_reverse_fk_is_popped(self):
        b = baker.Baker(models.Person)
        sentinel = [object()]
        attrs = {"name": "foo", "fk_related": sentinel}
        with self.assertNumQueries(0):
            (
                one_to_many,
                reverse_one_to_one,
                auto_now,
                gfks,
            ) = b._classify_attrs(attrs)
        # reverse one-to-many entries are removed from attrs (applied post-save)
        assert "fk_related" not in attrs
        assert one_to_many == {"fk_related": sentinel}
        assert reverse_one_to_one == {}
        assert auto_now == {}
        assert gfks == {}

    def test_auto_now_is_copied_not_popped(self):
        b = baker.Baker(models.ModelWithAutoNowFields)
        now = datetime.datetime(2023, 1, 1)
        attrs = {"sent_date": now, "created": now, "updated": now}
        with self.assertNumQueries(0):
            (
                one_to_many,
                reverse_one_to_one,
                auto_now,
                gfks,
            ) = b._classify_attrs(attrs)
        # auto_now/auto_now_add values are copied out for the post-save UPDATE
        # but left on attrs for the constructor; plain DateTimeFields are not.
        assert auto_now == {"created": now, "updated": now}
        assert attrs == {"sent_date": now, "created": now, "updated": now}

    @pytest.mark.skipif(
        not BAKER_CONTENTTYPES, reason="Django contenttypes is not installed"
    )
    def test_generic_foreign_key_is_popped(self):
        b = baker.Baker(models.DummyGenericForeignKeyModel)
        sentinel = object()
        attrs = {"content_object": sentinel}
        with self.assertNumQueries(0):
            (
                one_to_many,
                reverse_one_to_one,
                auto_now,
                gfks,
            ) = b._classify_attrs(attrs)
        assert "content_object" not in attrs
        assert gfks["content_object"]["value"] is sentinel
        assert gfks["content_object"]["content_type_field"] == "content_type"
        assert gfks["content_object"]["object_id_field"] == "object_id"


class TestSkipNullsTestCase:
    @pytest.mark.django_db
    def test_skip_null(self):
        dummy = baker.make(models.DummyNullFieldsModel)
        assert dummy.null_foreign_key is None
        assert dummy.null_integer_field is None


class TestFillNullsTestCase:
    @pytest.mark.django_db
    def test_create_nullable_many_to_many_if_flagged_and_fill_field_optional(self):
        classroom = baker.make(
            models.Classroom, make_m2m=True, _fill_optional=["students"]
        )
        assert classroom.students.count() == 5

    @pytest.mark.django_db
    def test_create_nullable_many_to_many_if_flagged_and_fill_optional(self):
        classroom = baker.make(models.Classroom, make_m2m=True, _fill_optional=True)
        assert classroom.students.count() == 5

    @pytest.mark.django_db
    def test_nullable_many_to_many_is_not_created_if_not_flagged_and_fill_optional(
        self,
    ):
        classroom = baker.make(models.Classroom, make_m2m=False, _fill_optional=True)
        assert classroom.students.count() == 0


class TestSkipBlanksTestCase:
    @pytest.mark.django_db
    def test_skip_blank(self):
        dummy = baker.make(models.DummyBlankFieldsModel)
        assert dummy.blank_char_field == ""
        assert dummy.blank_text_field == ""

    @pytest.mark.django_db
    def test_skip_blank_with_argument(self):
        dummy = baker.make(models.DummyBlankFieldsModel, _fill_optional=False)
        assert dummy.blank_char_field == ""
        assert dummy.blank_text_field == ""

    def test_skip_blank_when_preparing(self):
        dummy = baker.prepare(models.DummyBlankFieldsModel)
        assert dummy.blank_char_field == ""
        assert dummy.blank_text_field == ""

    def test_skip_blank_when_preparing_with_argument(self):
        dummy = baker.prepare(models.DummyBlankFieldsModel, _fill_optional=False)
        assert dummy.blank_char_field == ""
        assert dummy.blank_text_field == ""


class TestFillBlanksTestCase:
    @pytest.mark.django_db
    def test_fill_field_optional(self):
        dummy = baker.make(
            models.DummyBlankFieldsModel, _fill_optional=["blank_char_field"]
        )
        assert len(dummy.blank_char_field) == 50

    def test_fill_field_optional_when_preparing(self):
        dummy = baker.prepare(
            models.DummyBlankFieldsModel, _fill_optional=["blank_char_field"]
        )
        assert len(dummy.blank_char_field) == 50

    @pytest.mark.django_db
    def test_fill_wrong_field(self):
        with pytest.raises(AttributeError) as exc_info:
            baker.make(
                models.DummyBlankFieldsModel,
                _fill_optional=["blank_char_field", "wrong"],
            )

        msg = "_fill_optional field(s) ['wrong'] are not related to model DummyBlankFieldsModel"
        assert msg in str(exc_info.value)

    @pytest.mark.django_db
    def test_fill_wrong_fields_with_parent(self):
        with pytest.raises(AttributeError):
            baker.make(models.SubclassOfAbstract, _fill_optional=["name", "wrong"])

    @pytest.mark.django_db
    def test_fill_many_optional(self):
        dummy = baker.make(
            models.DummyBlankFieldsModel,
            _fill_optional=["blank_char_field", "blank_text_field"],
        )
        assert len(dummy.blank_text_field) == 300

    @pytest.mark.django_db
    def test_fill_all_optional(self):
        dummy = baker.make(models.DummyBlankFieldsModel, _fill_optional=True)
        assert len(dummy.blank_char_field) == 50
        assert len(dummy.blank_text_field) == 300

    def test_fill_all_optional_when_preparing(self):
        dummy = baker.prepare(models.DummyBlankFieldsModel, _fill_optional=True)
        assert len(dummy.blank_char_field) == 50
        assert len(dummy.blank_text_field) == 300

    @pytest.mark.django_db
    def test_fill_optional_with_integer(self):
        with pytest.raises(TypeError):
            baker.make(models.DummyBlankFieldsModel, _fill_optional=1)

    @pytest.mark.django_db
    def test_fill_optional_with_default(self):
        dummy = baker.make(models.DummyDefaultFieldsModel, _fill_optional=True)
        assert dummy.default_callable_int_field == 12
        assert isinstance(dummy.default_callable_datetime_field, datetime.datetime)

    @pytest.mark.django_db
    def test_fill_optional_with_default_unknown_class(self):
        dummy = baker.make(models.DummyDefaultFieldsModel, _fill_optional=True)
        assert dummy.default_unknown_class_field == 42


class TestFillAutoFieldsTestCase:
    @pytest.mark.django_db
    def test_fill_autofields_with_provided_value(self):
        baker.make(models.DummyEmptyModel, id=237)
        saved_dummy = models.DummyEmptyModel.objects.get()
        assert saved_dummy.id == 237

    @pytest.mark.django_db
    def test_fill_autofields_with_provided_iterator_and_quantity(self):
        baker.make(models.DummyEmptyModel, id=iter([11, 12, 13]), _quantity=3)
        assert list(
            models.DummyEmptyModel.objects.order_by("id").values_list("id", flat=True)
        ) == [11, 12, 13]

    @pytest.mark.django_db
    def test_fill_autofields_with_cycle_and_quantity(self):
        baker.make(
            models.DummyEmptyModel, id=itertools.cycle(range(1, 11)), _quantity=10
        )
        assert list(
            models.DummyEmptyModel.objects.order_by("id").values_list("id", flat=True)
        ) == list(range(1, 11))

    @pytest.mark.django_db
    def test_keeps_prepare_autovalues(self):
        dummy = baker.prepare(models.DummyEmptyModel, id=543)
        assert dummy.id == 543
        dummy.save()
        saved_dummy = models.DummyEmptyModel.objects.get()
        assert saved_dummy.id == 543


class TestSkipDefaultsTestCase:
    @pytest.mark.django_db
    def test_skip_fields_with_default(self):
        dummy = baker.make(models.DummyDefaultFieldsModel)
        assert dummy.default_char_field == "default"
        assert dummy.default_text_field == "default"
        assert dummy.default_int_field == 123
        assert dummy.default_float_field == 123.0
        assert dummy.default_date_field == "2012-01-01"
        assert dummy.default_date_time_field == tz_aware(datetime.datetime(2012, 1, 1))
        assert dummy.default_time_field == "00:00:00"
        assert dummy.default_decimal_field == Decimal("0")
        assert dummy.default_email_field == "foo@bar.org"
        assert dummy.default_slug_field == "a-slug"
        assert dummy.default_unknown_class_field == 42
        assert dummy.default_callable_int_field == 12
        assert isinstance(dummy.default_callable_datetime_field, datetime.datetime)


class TestBakerHandlesModelWithNext:
    @pytest.mark.django_db
    def test_creates_instance_for_model_with_next(self):
        instance = baker.make(
            models.BaseModelForNext,
            fk=baker.make(models.ModelWithNext),
        )

        assert instance.id
        assert instance.fk.id
        assert instance.fk.attr
        assert instance.fk.next() == "foo"


class TestBakerHandlesModelWithList:
    @pytest.mark.django_db
    def test_creates_instance_for_model_with_list(self):
        instance = baker.make(models.BaseModelForList, fk=["foo"])

        assert instance.id
        assert instance.fk == ["foo"]


class TestBakerGeneratesIPAddresses:
    @pytest.mark.django_db
    def test_create_model_with_valid_ips(self):
        form_data = {
            "ipv4_field": random_gen.gen_ipv4(),
            "ipv6_field": random_gen.gen_ipv6(),
            "ipv46_field": random_gen.gen_ipv46(),
        }
        assert DummyGenericIPAddressFieldForm(form_data).is_valid()


class TestBakerAllowsSaveParameters(TestCase):
    databases = ["default", settings.EXTRA_DB]

    def test_allows_save_kwargs_on_baker_make(self):
        owner = baker.make(models.Person)
        dog = baker.make(models.ModelWithOverwrittenSave, _save_kwargs={"owner": owner})
        assert owner == dog.owner

        dog1, dog2 = baker.make(
            models.ModelWithOverwrittenSave, _save_kwargs={"owner": owner}, _quantity=2
        )
        assert dog1.owner == owner
        assert dog2.owner == owner

    def test_allow_user_to_specify_database_via_save_kwargs_for_retro_compatibility(
        self,
    ):
        profile = baker.make(models.Profile, _save_kwargs={"using": settings.EXTRA_DB})
        qs = models.Profile.objects.using(settings.EXTRA_DB).all()

        assert qs.count() == 1
        assert profile in qs


class TestBakerSupportsMultiDatabase(TestCase):
    databases = ["default", settings.EXTRA_DB]

    def test_allow_user_to_specify_database_via_using(self):
        profile = baker.make(models.Profile, _using=settings.EXTRA_DB)
        qs = models.Profile.objects.using(settings.EXTRA_DB).all()

        assert qs.count() == 1
        assert profile in qs

    def test_related_fk_database_specified_via_using_kwarg(self):
        dog = baker.make(models.Dog, _using=settings.EXTRA_DB)
        dog_qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        assert dog_qs.count() == 1
        assert dog in dog_qs

        person_qs = models.Person.objects.using(settings.EXTRA_DB).all()
        assert person_qs.count() == 1
        assert dog.owner in person_qs

    def test_allow_user_to_specify_database_via_using_combined_with_bulk_create(
        self,
    ):
        baker.make(
            models.Profile, _using=settings.EXTRA_DB, _quantity=10, _bulk_create=True
        )
        qs = models.Profile.objects.using(settings.EXTRA_DB).all()

        assert qs.count() == 10

    def test_related_fk_database_specified_via_using_kwarg_combined_with_quantity(self):
        dogs = baker.make(models.Dog, _using=settings.EXTRA_DB, _quantity=5)
        dog_qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        person_qs = models.Person.objects.using(settings.EXTRA_DB).all()

        assert person_qs.count() == 5
        assert dog_qs.count() == 5
        for dog in dogs:
            assert dog in dog_qs
            assert dog.owner in person_qs

    def test_related_fk_database_specified_via_using_kwarg_combined_with_bulk_create(
        self,
    ):
        baker.make(
            models.PaymentBill,
            _quantity=5,
            _bulk_create=True,
            _using=settings.EXTRA_DB,
        )

        assert models.PaymentBill.objects.all().using(settings.EXTRA_DB).count() == 5
        assert models.User.objects.all().using(settings.EXTRA_DB).count() == 5
        assert models.PaymentBill.objects.using("default").count() == 0
        assert models.User.objects.using("default").count() == 0

    def test_bulk_create_keeps_mixed_saved_and_unsaved_fks_on_original_objects(self):
        saved_user = baker.make(models.User, _using=settings.EXTRA_DB)
        unsaved_user = baker.prepare(models.User, _using=settings.EXTRA_DB)

        bills = baker.make(
            models.PaymentBill,
            user=iter([saved_user, unsaved_user]),
            _quantity=2,
            _bulk_create=True,
            _using=settings.EXTRA_DB,
        )

        assert bills[0].user == saved_user
        assert bills[1].user == unsaved_user
        assert models.PaymentBill.objects.using(settings.EXTRA_DB).count() == 2
        assert models.User.objects.using(settings.EXTRA_DB).count() == 2

    def test_bulk_create_with_using_keeps_nested_fk_on_same_db(self):
        baker.make(
            models.PaymentBill,
            user__profile__email="valid@example.com",
            _quantity=1,
            _bulk_create=True,
            _using=settings.EXTRA_DB,
        )

        assert models.PaymentBill.objects.using(settings.EXTRA_DB).count() == 1
        assert models.User.objects.using(settings.EXTRA_DB).count() == 1
        assert models.Profile.objects.using(settings.EXTRA_DB).count() == 1
        assert models.Profile.objects.using("default").count() == 0

    def test_bulk_create_with_using_saves_m2m_on_same_db(self):
        person = baker.make(models.Person, _using=settings.EXTRA_DB)
        baker.make(
            models.Classroom,
            students=[person],
            _quantity=2,
            _bulk_create=True,
            _using=settings.EXTRA_DB,
        )

        through = models.Classroom.students.through
        assert through.objects.using(settings.EXTRA_DB).count() == 2
        assert through.objects.using("default").count() == 0

    def test_bulk_create_with_using_saves_fk_m2m_on_same_db(self):
        dog = baker.make(models.Dog, _using=settings.EXTRA_DB)
        baker.make(
            models.HomeOwner,
            home__dogs=[dog],
            _quantity=2,
            _bulk_create=True,
            _using=settings.EXTRA_DB,
        )

        through = models.Home.dogs.through
        assert through.objects.using(settings.EXTRA_DB).count() == 2
        assert through.objects.using("default").count() == 0

    def test_allow_recipe_to_specify_database_via_using(self):
        dog = baker.make_recipe("generic.homeless_dog", _using=settings.EXTRA_DB)
        qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        assert qs.count() == 1
        assert dog in qs

    def test_recipe_related_fk_database_specified_via_using_kwarg(self):
        dog = baker.make_recipe("generic.dog", _using=settings.EXTRA_DB)
        dog_qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        person_qs = models.Person.objects.using(settings.EXTRA_DB).all()
        dog.refresh_from_db()
        assert dog.owner
        assert dog_qs.count() == 1
        assert dog in dog_qs
        assert person_qs.count() == 1
        assert dog.owner in person_qs

    def test_recipe_related_fk_database_specified_via_using_kwarg_and_quantity(self):
        dogs = baker.make_recipe("generic.dog", _using=settings.EXTRA_DB, _quantity=5)
        dog_qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        person_qs = models.Person.objects.using(settings.EXTRA_DB).all()
        assert dog_qs.count() == 5
        # since we're using recipes, all dogs belong to the same owner
        assert person_qs.count() == 1
        for dog in dogs:
            dog.refresh_from_db()
            assert dog in dog_qs
            assert dog.owner in person_qs

    def test_related_m2m_database_specified_via_using_kwarg(self):
        baker.make(models.Dog, _using=settings.EXTRA_DB, make_m2m=True)
        dog_qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        assert dog_qs.count() == MAX_MANY_QUANTITY + 1
        assert not models.Dog.objects.exists()

    def test_related_m2m_database_specified_via_using_kwarg_and_quantity(self):
        qtd = 3
        baker.make(models.Dog, _using=settings.EXTRA_DB, make_m2m=True, _quantity=qtd)
        dog_qs = models.Dog.objects.using(settings.EXTRA_DB).all()
        assert dog_qs.count() == MAX_MANY_QUANTITY * qtd + qtd
        assert not models.Dog.objects.exists()

    def test_create_many_to_many_with_through_option_and_custom_db(self):
        # School student's attr is a m2m relationship with a model through
        school = baker.make(models.School, make_m2m=True, _using=settings.EXTRA_DB)
        assert models.School.objects.using(settings.EXTRA_DB).count() == 1
        assert (
            school.students.using(settings.EXTRA_DB).count() == baker.MAX_MANY_QUANTITY
        )
        assert (
            models.SchoolEnrollment.objects.using(settings.EXTRA_DB).count()
            == baker.MAX_MANY_QUANTITY
        )
        assert (
            models.Person.objects.using(settings.EXTRA_DB).count()
            == baker.MAX_MANY_QUANTITY
        )

    def test_recipe_m2m_with_custom_db(self):
        school = baker.make_recipe(
            "generic.paulo_freire_school", _using=settings.EXTRA_DB, make_m2m=True
        )
        school.refresh_from_db()
        assert school.pk
        assert school.name == "Escola Municipal Paulo Freire"
        assert models.School.objects.using(settings.EXTRA_DB).count() == 1
        assert (
            school.students.using(settings.EXTRA_DB).count() == baker.MAX_MANY_QUANTITY
        )
        assert (
            models.SchoolEnrollment.objects.using(settings.EXTRA_DB).count()
            == baker.MAX_MANY_QUANTITY
        )
        assert (
            models.Person.objects.using(settings.EXTRA_DB).count()
            == baker.MAX_MANY_QUANTITY
        )

        assert not models.School.objects.exists()
        assert not models.SchoolEnrollment.objects.exists()
        assert not models.Person.objects.exists()


class TestBakerAutomaticallyRefreshFromDB:
    @pytest.mark.django_db
    def test_refresh_from_db_if_true(self):
        person = baker.make(
            models.Person, birthday="2017-02-01", _refresh_after_create=True
        )

        assert person.birthday == datetime.date(2017, 2, 1)

    @pytest.mark.django_db
    def test_do_not_refresh_from_db_if_false(self):
        person = baker.make(
            models.Person, birthday="2017-02-01", _refresh_after_create=False
        )

        assert person.birthday == "2017-02-01"
        assert person.birthday != datetime.date(2017, 2, 1)

    @pytest.mark.django_db
    def test_do_not_refresh_from_db_by_default(self):
        person = baker.make(models.Person, birthday="2017-02-01")

        assert person.birthday == "2017-02-01"
        assert person.birthday != datetime.date(2017, 2, 1)


class TestBakerMakeCanFetchInstanceFromDefaultManager:
    @pytest.mark.django_db
    def test_annotation_within_manager_get_queryset_are_run_on_make(self):
        """A custom model Manager can be used within make().

        Passing ``_from_manager='objects'`` will force ``baker.make()``
        to return an instance that has been going through a given
        Manager, thus calling its ``get_queryset()`` method and associated
        code, like default annotations. As such the instance will have
        the same fields as one created in the application.

        """
        movie = baker.make(models.MovieWithAnnotation)
        with pytest.raises(AttributeError):
            assert movie.name

        movie = baker.make(
            models.MovieWithAnnotation,
            title="Old Boy",
            _from_manager="objects",
        )
        assert movie.title == movie.name


class TestCreateM2MWhenBulkCreate(TestCase):
    """Tests for M2M field population when using _bulk_create=True."""

    @pytest.mark.django_db
    def test_create(self):
        person = baker.make(models.Person)

        with self.assertNumQueries(11):
            baker.make(
                models.Classroom, students=[person], _quantity=10, _bulk_create=True
            )
        c1, c2 = models.Classroom.objects.all()[:2]
        assert list(c1.students.all()) == list(c2.students.all()) == [person]

    @pytest.mark.django_db
    def test_make_should_create_objects_using_reverse_name(self):
        classroom = baker.make(models.Classroom)

        with self.assertNumQueries(21):
            baker.make(
                models.Person,
                classroom_set=[classroom],
                _quantity=10,
                _bulk_create=True,
            )
        s1, s2 = models.Person.objects.all()[:2]
        assert (
            list(s1.classroom_set.all()) == list(s2.classroom_set.all()) == [classroom]
        )

    @pytest.mark.django_db
    def test_make_using_reverse_name_with_related_query_name(self):
        store = baker.make(models.Store)

        people = baker.make(
            models.Person, employers=[store], _quantity=2, _bulk_create=True
        )
        for person in people:
            assert list(person.employers.all()) == [store]

    @pytest.mark.django_db
    def test_reverse_m2m_callable_is_resolved_once_per_entry(self):
        first, second = baker.make(models.Store, _quantity=2)
        values = iter([[first], [second]])

        one, two = baker.make(
            models.Person,
            employers=lambda: next(values),
            _quantity=2,
            _bulk_create=True,
        )

        assert list(one.employers.all()) == [first]
        assert list(two.employers.all()) == [second]

    @pytest.mark.django_db
    def test_create_with_field_with_related_name(self):
        """Regression test for M2M fields that define an explicit related_name.

        Store.customers uses related_name="favorite_stores". This test ensures
        that bulk_create correctly populates the through table using the field's
        actual column names rather than the related_name attribute, which was
        the source of a TypeError in earlier versions.
        """
        person = baker.make(models.Person)

        with self.assertNumQueries(11):
            baker.make(
                models.Store, customers=[person], _quantity=10, _bulk_create=True
            )
        for store in models.Store.objects.all():
            assert list(store.customers.all()) == [person]

    @pytest.mark.django_db
    def test_create_through_foreign_key_field(self):
        """Regression test for M2M fields on FK-related objects with _bulk_create=True.

        When a M2M value is specified via double-underscore lookup (e.g. home__dogs=[dog]),
        baker must apply that M2M relationship to the saved FK object after bulk_create
        completes. Previously, the M2M was stored in the sub-baker's m2m_dict during
        prepare() but was never applied because _handle_m2m() is gated behind commit=True,
        and _save_related_objs() only persists FK rows without touching M2M.
        """
        dog = baker.make(models.Dog)
        baker.make(models.HomeOwner, home__dogs=[dog], _quantity=10, _bulk_create=True)

        for owner in models.HomeOwner.objects.all():
            assert list(owner.home.dogs.all()) == [dog]


class TestBakerSeeded:
    @pytest.fixture
    def reset_seed(self):
        old_state = random_gen.baker_random.getstate()
        yield
        random_gen.baker_random.setstate(old_state)
        baker.Baker._global_seed = baker.Baker.SENTINEL

    @pytest.mark.django_db
    def test_seed(self, reset_seed):
        baker.seed(1)
        assert baker.Baker._global_seed == 1
        assert random_gen.gen_integer() == 55195912693

    @pytest.mark.django_db
    def test_unseeded(self):
        assert baker.Baker._global_seed is baker.Baker.SENTINEL


class TestAutoNowFields:
    @pytest.mark.django_db
    @pytest.mark.parametrize("use_tz", [False, True])
    def test_make_with_auto_now(self, use_tz, settings):
        settings.USE_TZ = use_tz
        now = tz_aware(datetime.datetime(2023, 10, 20, 15, 30))

        instance = baker.make(
            models.ModelWithAutoNowFields,
            created=now,
            updated=now,
            sent_date=now,
        )

        assert instance.created == now
        assert instance.updated == now
        assert instance.sent_date == now

        # Should not update after refreshing from the db
        instance.refresh_from_db()
        assert instance.created == now
        assert instance.updated == now
        assert instance.sent_date == now

    @pytest.mark.django_db
    def test_make_with_auto_now_and_fill_optional(self):
        instance = baker.make(
            models.ModelWithAutoNowFields,
            _fill_optional=True,
        )
        created, updated, sent_date = (
            instance.created,
            instance.updated,
            instance.sent_date,
        )

        # Should not update after refreshing from the db
        instance.refresh_from_db()
        assert instance.created == created
        assert instance.updated == updated
        assert instance.sent_date == sent_date

    @pytest.mark.django_db(databases=["default", settings.EXTRA_DB])
    def test_make_with_auto_now_on_non_default_database(self):
        sent_date = tz_aware(datetime.datetime(2023, 10, 20, 15, 30))

        instance = baker.make(
            models.ModelWithAutoNowFields,
            created=sent_date,
            updated=sent_date,
            sent_date=sent_date,
            _using=settings.EXTRA_DB,
        )

        # Values should be persisted on the requested database, not just set on
        # the in-memory instance
        persisted = models.ModelWithAutoNowFields.objects.using(settings.EXTRA_DB).get(
            pk=instance.pk
        )
        assert persisted.created == sent_date
        assert persisted.updated == sent_date
        assert persisted.sent_date == sent_date

    @pytest.mark.django_db
    def test_make_with_auto_now_and_custom_manager_name(self):
        created = tz_aware(datetime.datetime(2023, 10, 20, 15, 30))

        instance = baker.make(
            models.ModelWithAutoNowAndCustomManagerName,
            created=created,
        )

        persisted = models.ModelWithAutoNowAndCustomManagerName.entries.get(
            pk=instance.pk
        )
        assert persisted.created == created

    @pytest.mark.django_db
    def test_make_with_auto_now_and_filtered_default_manager(self):
        created = tz_aware(datetime.datetime(2023, 10, 20, 15, 30))

        instance = baker.make(
            models.ModelWithAutoNowAndFilteredManager,
            created=created,
        )

        persisted = models.ModelWithAutoNowAndFilteredManager.all_objects.get(
            pk=instance.pk
        )
        assert persisted.created == created


class TestFieldSpecificIntegerGenerators:
    @pytest.mark.django_db
    def test_gen_positive_small_integer_works_safely(self):
        obj = baker.make(
            models.DummyPositiveIntModel,
            positive_small_int_field=random_gen.gen_positive_small_integer(),
        )

        assert 0 <= obj.positive_small_int_field <= 32767

    @pytest.mark.django_db
    def test_field_specific_generators_respect_constraints(self):
        obj = baker.make(
            models.DummyPositiveIntModel,
            positive_small_int_field=random_gen.gen_positive_small_integer(
                min_int=100, max_int=200
            ),
        )

        assert 100 <= obj.positive_small_int_field <= 200

    def test_gen_integer_shows_deprecation_warning_with_default_bounds(self):
        import warnings

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")

            # Using default bounds should trigger the deprecation warning
            value = random_gen.gen_integer()

            assert len(w) == 1
            assert issubclass(w[0].category, DeprecationWarning)
            assert "gen_integer() may cause overflow errors" in str(w[0].message)
            assert "gen_positive_small_integer()" in str(w[0].message)

        assert isinstance(value, int)

    def test_gen_integer_no_warning_with_explicit_bounds(self):
        import warnings

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")

            # Using explicit bounds should NOT trigger the warning
            value = random_gen.gen_integer(min_int=1, max_int=100)

            assert len(w) == 0

        assert 1 <= value <= 100

    @pytest.mark.django_db
    def test_automatic_generation_still_works(self):
        obj = baker.make(models.DummyPositiveIntModel)

        assert 0 <= obj.positive_small_int_field <= 32767
        assert isinstance(obj.positive_int_field, int)
        assert isinstance(obj.positive_big_int_field, int)

    @pytest.mark.django_db
    def test_gen_small_integer_works(self):
        obj = baker.make(
            models.DummyIntModel,
            small_int_field=random_gen.gen_small_integer(),
        )

        assert -32768 <= obj.small_int_field <= 32767

    @pytest.mark.django_db
    def test_gen_regular_integer_works(self):
        obj = baker.make(
            models.DummyIntModel,
            int_field=random_gen.gen_regular_integer(),
        )

        assert -2147483648 <= obj.int_field <= 2147483647

    @pytest.mark.django_db
    def test_gen_big_integer_works(self):
        obj = baker.make(
            models.DummyIntModel,
            big_int_field=random_gen.gen_big_integer(),
        )

        assert -9223372036854775808 <= obj.big_int_field <= 9223372036854775807

    @pytest.mark.django_db
    def test_gen_positive_integer_works(self):
        obj = baker.make(
            models.DummyPositiveIntModel,
            positive_int_field=random_gen.gen_positive_integer(),
        )

        assert 0 <= obj.positive_int_field <= 2147483647

    @pytest.mark.django_db
    def test_gen_positive_big_integer_works(self):
        obj = baker.make(
            models.DummyPositiveIntModel,
            positive_big_int_field=random_gen.gen_positive_big_integer(),
        )

        assert 0 <= obj.positive_big_int_field <= 9223372036854775807

    def test_signed_fields_can_generate_negative_values(self):
        # Generate multiple values to increase chance of getting negatives
        values = [random_gen.gen_small_integer() for _ in range(50)]
        assert any(v < 0 for v in values), "Should generate some negative values"

    def test_positive_fields_include_zero(self):
        # Generate multiple values to verify non-negative range
        values = [random_gen.gen_positive_small_integer() for _ in range(100)]
        # All values should be >= 0 per Django's PositiveSmallIntegerField definition
        assert all(v >= 0 for v in values), "All values should be non-negative"

    @pytest.mark.django_db
    def test_custom_range_overrides_field_defaults(self):
        obj = baker.make(
            models.DummyIntModel,
            int_field=random_gen.gen_regular_integer(min_int=-10, max_int=10),
        )

        assert -10 <= obj.int_field <= 10

    @pytest.mark.django_db
    def test_automatic_generation_for_all_signed_fields(self):
        obj = baker.make(models.DummyIntModel)

        assert -32768 <= obj.small_int_field <= 32767
        assert -2147483648 <= obj.int_field <= 2147483647
        assert -9223372036854775808 <= obj.big_int_field <= 9223372036854775807

    def test_auto_field_generators_start_from_one(self):
        # Auto fields should never generate 0 or negative values
        values = [random_gen.gen_auto_field() for _ in range(100)]
        assert all(v >= 1 for v in values), "AutoField values should be >= 1"

        big_values = [random_gen.gen_big_auto_field() for _ in range(100)]
        assert all(v >= 1 for v in big_values), "BigAutoField values should be >= 1"

        small_values = [random_gen.gen_small_auto_field() for _ in range(100)]
        assert all(v >= 1 for v in small_values), "SmallAutoField values should be >= 1"


class TestReverseRelations:
    """Regression tests for issue #575.

    ManyToOneRel doesn't have has_default(), so if a reverse relation
    leaks past _skip_field into generate_value(), it crashes with
    AttributeError. Baker.get_fields() normally filters these out via
    related_objects subtraction, but _skip_field is the proper safety net.
    """

    def test_skip_field_skips_many_to_one_rel(self):
        reverse_rel = next(
            f for f in models.Person._meta.get_fields() if isinstance(f, ManyToOneRel)
        )
        baker_instance = baker.Baker(models.Person)
        baker_instance.fill_in_optional = True
        assert baker_instance._skip_field(reverse_rel) is True

    def test_skip_field_skips_hidden_many_to_one_rel(self):
        """Hidden reverse relations (related_name='+') are also skipped."""
        hidden_rel = next(
            f
            for f in models.Person._meta.get_fields(include_hidden=True)
            if isinstance(f, ManyToOneRel) and f.hidden
        )
        baker_instance = baker.Baker(models.Person)
        baker_instance.fill_in_optional = True
        assert baker_instance._skip_field(hidden_rel) is True

    def test_generate_value_crashes_on_many_to_one_rel(self):
        """Verify that ManyToOneRel reaching generate_value causes the reported crash."""
        reverse_rel = next(
            f for f in models.Person._meta.get_fields() if isinstance(f, ManyToOneRel)
        )
        baker_instance = baker.Baker(models.Person)
        with pytest.raises(AttributeError, match="has_default"):
            baker_instance.generate_value(reverse_rel)


class TestFullClean:
    @pytest.mark.django_db
    def test_make_with_full_clean_valid(self):
        """_full_clean=True does not interfere with valid objects."""
        profile = baker.make(models.Profile, _full_clean=True)
        assert profile.pk is not None

    @pytest.mark.django_db
    def test_make_with_full_clean_raises_on_invalid(self):
        """_full_clean=True raises ValidationError for invalid field values."""
        with pytest.raises(ValidationError):
            baker.make(models.Profile, email="not-an-email", _full_clean=True)

    @pytest.mark.django_db
    def test_make_with_full_clean_no_db_entry_on_error(self):
        """No DB row is created when _full_clean=True raises ValidationError."""
        with pytest.raises(ValidationError):
            baker.make(models.Profile, email="not-an-email", _full_clean=True)
        assert models.Profile.objects.count() == 0

    @pytest.mark.django_db
    def test_make_with_full_clean_validates_generated_related_objects(self):
        """_full_clean=True validates autogenerated related FK objects."""
        with pytest.raises(ValidationError):
            baker.make(
                models.PaymentBill,
                user__profile__email="not-an-email",
                _full_clean=True,
            )
        assert models.Profile.objects.count() == 0
        assert models.User.objects.count() == 0
        assert models.PaymentBill.objects.count() == 0

    @pytest.mark.django_db
    def test_prepare_with_full_clean_raises_on_invalid(self):
        """_full_clean=True on prepare() validates without hitting the DB."""
        with pytest.raises(ValidationError):
            baker.prepare(models.Profile, email="not-an-email", _full_clean=True)
        assert models.Profile.objects.count() == 0

    @pytest.mark.django_db
    def test_bulk_create_with_full_clean_rolls_back_on_error(self):
        """_full_clean=True with _bulk_create=True rolls back all entries on error."""
        with pytest.raises(ValidationError):
            baker.make(
                models.Profile,
                email="not-an-email",
                _quantity=5,
                _bulk_create=True,
                _full_clean=True,
            )
        assert models.Profile.objects.count() == 0

    @pytest.mark.django_db
    def test_bulk_create_with_full_clean_valid(self):
        """_full_clean=True with _bulk_create=True persists all entries when valid."""
        profiles = baker.make(
            models.Profile,
            _quantity=3,
            _bulk_create=True,
            _full_clean=True,
        )
        assert len(profiles) == 3
        assert models.Profile.objects.count() == 3

    @pytest.mark.django_db
    def test_bulk_create_with_full_clean_validates_generated_related_objects(self):
        """_full_clean=True with _bulk_create=True validates generated FKs."""
        with pytest.raises(ValidationError):
            baker.make(
                models.PaymentBill,
                user__profile__email=iter(["valid@example.com", "not-an-email"]),
                _quantity=2,
                _bulk_create=True,
                _full_clean=True,
            )
        assert models.Profile.objects.count() == 0
        assert models.User.objects.count() == 0
        assert models.PaymentBill.objects.count() == 0

    @pytest.mark.django_db
    def test_bulk_create_routes_related_writes_after_clean(self, settings):
        profile = baker.make(models.Profile)
        users = baker.prepare(
            models.User, profile=profile, username="Tenant", _quantity=2
        )

        class UserRouter:
            def db_for_write(self, model, **hints):
                if model is models.User:
                    assert hints["instance"].username == "tenant"

        def clean(user):
            user.username = user.username.lower()

        settings.DATABASE_ROUTERS = [UserRouter()]
        with patch.object(models.User, "clean", clean):
            baker.make(
                models.PaymentBill,
                user=iter(users),
                _quantity=2,
                _bulk_create=True,
                _full_clean=True,
            )

        assert models.User.objects.filter(username="tenant").count() == 2

    @pytest.mark.django_db
    @pytest.mark.parametrize("with_signal", [False, True])
    def test_bulk_create_with_full_clean_rejects_duplicate_related_unique_value(
        self, with_signal
    ):
        def receiver(sender, instance, **kwargs):
            pass

        if with_signal:
            pre_save.connect(receiver, sender=models.DummyUniqueIntegerFieldModel)
        try:
            with pytest.raises(ValidationError):
                baker.make(
                    models.ModelWithFkToUniqueValue,
                    target__value=1,
                    _quantity=2,
                    _bulk_create=True,
                    _full_clean=True,
                )
        finally:
            pre_save.disconnect(receiver, sender=models.DummyUniqueIntegerFieldModel)
        assert models.DummyUniqueIntegerFieldModel.objects.count() == 0

    @pytest.mark.django_db
    def test_bulk_create_with_full_clean_saves_related_object_with_pk_set_in_clean(
        self,
    ):
        obj = baker.make(
            models.ModelWithFkToPkInClean, _bulk_create=True, _full_clean=True
        )

        assert obj.target_id == "cleaned"
        assert models.ModelAssigningPkInClean.objects.filter(pk="cleaned").exists()

    @pytest.mark.django_db
    def test_bulk_create_with_full_clean_does_not_validate_existing_related_objects(
        self,
    ):
        profile = baker.make(models.Profile, email="not-an-email")
        users = baker.make(
            models.User,
            profile=profile,
            _quantity=2,
            _bulk_create=True,
            _full_clean=True,
        )
        assert len(users) == 2
        assert models.User.objects.count() == 2

    @pytest.mark.django_db
    def test_bulk_create_with_full_clean_handles_generated_required_fk(self):
        """_full_clean=True validates after generated FK dependencies are saved."""
        bills = baker.make(
            models.PaymentBill,
            _quantity=2,
            _bulk_create=True,
            _full_clean=True,
        )
        assert len(bills) == 2
        assert models.PaymentBill.objects.count() == 2
        assert models.User.objects.count() == 2


class TestGetFields:
    """Tests for Baker.get_fields()."""

    def test_get_fields_excludes_related_objects(self):
        """get_fields() must not include reverse relations."""
        baker_instance = baker.Baker(models.Person)
        fields = set(baker_instance.get_fields())
        related_objects = set(models.Person._meta.related_objects)
        assert not fields & related_objects

    def test_get_fields_returns_concrete_and_m2m_fields(self):
        """get_fields() returns concrete fields plus many-to-many fields."""
        result = baker.Baker(models.Person).get_fields()
        expected = (
            *models.Person._meta.fields,
            *models.Person._meta.many_to_many,
        )
        assert result == expected

    def test_get_fields_includes_private_fields(self):
        """get_fields() includes private fields (e.g. GFK fields)."""
        fields = baker.Baker(models.ModelWithPrivateField).get_fields()
        assert "marker" in {f.name for f in fields}
