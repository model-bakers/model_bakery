from unittest.mock import patch

from django.db import connection
from django.db.models.signals import post_save

import pytest

from model_bakery import baker
from model_bakery.recipe import Recipe, related
from tests.generic import models

pytestmark = pytest.mark.django_db


class TestBulkCreate:
    def test_make_quantity_respecting_bulk_create_parameter(
        self, django_assert_num_queries
    ):
        query_count = 1
        with django_assert_num_queries(query_count):
            baker.make(models.Person, _quantity=5, _bulk_create=True)
        assert models.Person.objects.count() == 5

        with django_assert_num_queries(query_count):
            people = baker.make(
                models.Person, name="George Washington", _quantity=5, _bulk_create=True
            )
            assert all(p.name == "George Washington" for p in people)

        with django_assert_num_queries(query_count):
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


class TestBulkCreateRelatedObjects:
    def test_bulk_create_multiple_one_to_one(self, django_assert_num_queries):
        query_count = 2 if connection.features.can_return_rows_from_bulk_insert else 6
        with django_assert_num_queries(query_count):
            baker.make(models.LonelyPerson, _quantity=5, _bulk_create=True)

        assert models.LonelyPerson.objects.count() == 5
        assert models.Person.objects.count() == 5

    def test_chaining_bulk_create_reduces_query_count(self, django_assert_num_queries):
        query_count = 3
        with django_assert_num_queries(query_count):
            baker.make(models.Person, _quantity=5, _bulk_create=True)
            person_iter = models.Person.objects.all().iterator()
            baker.make(
                models.LonelyPerson,
                only_friend=person_iter,
                _quantity=5,
                _bulk_create=True,
            )
            # 2 bulk create and 1 select on Person

        assert models.LonelyPerson.objects.count() == 5
        assert models.Person.objects.count() == 5

    def test_bulk_create_multiple_fk(self, django_assert_num_queries):
        query_count = 2 if connection.features.can_return_rows_from_bulk_insert else 6
        with django_assert_num_queries(query_count):
            baker.make(models.PaymentBill, _quantity=5, _bulk_create=True)

        assert models.PaymentBill.objects.count() == 5
        assert models.User.objects.count() == 5

    def test_bulk_create_saves_fks_individually_without_returned_pks(
        self, django_assert_num_queries
    ):
        with (
            patch.object(
                type(connection.features), "can_return_rows_from_bulk_insert", False
            ),
            django_assert_num_queries(3),
        ):
            baker.make(models.PaymentBill, _quantity=2, _bulk_create=True)

        assert models.PaymentBill.objects.values("user_id").distinct().count() == 2

    def test_bulk_create_shared_unsaved_fk_is_inserted_once(self):
        user = baker.prepare(models.User)
        bills = baker.make(
            models.PaymentBill, user=user, _quantity=3, _bulk_create=True
        )

        assert models.User.objects.count() == 1
        assert {bill.user_id for bill in bills} == {user.pk}

    def test_bulk_create_saves_loaded_fk_with_cleared_pk(self):
        user = baker.make(models.User)
        user.pk = None
        user.username = "copy"

        bill = baker.make(models.PaymentBill, user=user, _bulk_create=True)

        assert models.User.objects.count() == 2
        assert bill.user_id == user.pk

    def test_bulk_create_skips_saved_fk_with_zero_pk_and_its_dependencies(self):
        user = baker.make(models.User, pk=0)
        user.profile = baker.prepare(models.Profile)

        bill = baker.make(models.PaymentBill, user=user, _bulk_create=True)

        assert bill.user_id == 0
        assert models.User.objects.count() == 1
        assert not models.Profile.objects.exists()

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

    def test_bulk_create_self_referencing_fk_chain(self):
        root = baker.prepare(models.Category, parent=None)
        child = baker.prepare(models.Category, parent=root)
        categories = baker.make(
            models.Category, parent=iter([child, root]), _quantity=2, _bulk_create=True
        )

        assert models.Category.objects.count() == 4
        assert categories[0].parent.parent == root

    def test_bulk_create_fk_to_model_with_order_with_respect_to(self):
        baker.make(models.DogWalk, _quantity=2, _bulk_create=True)

        assert list(models.Dog.objects.values_list("_order", flat=True)) == [0, 0]


class TestBulkCreateReverseForeignKey:
    def test_related_recipes_are_created_for_each_entry(self):
        ladies = baker.make_recipe(
            "tests.generic.dog_lady", _quantity=2, _bulk_create=True
        )

        assert models.Person.objects.count() == 2
        for lady in ladies:
            assert [dog.breed for dog in lady.dog_set.all()] == ["Pug", "Basset"]

    def test_objects_are_assigned(self):
        bills = baker.make(models.PaymentBill, _quantity=2)

        user = baker.make(models.User, paymentbill_set=bills, _bulk_create=True)

        assert set(user.paymentbill_set.all()) == set(bills)

    def test_callable_is_resolved_once_per_entry(self):
        first, second = baker.make(models.PaymentBill, _quantity=2)
        values = iter([[first], [second]])

        one, two = baker.make(
            models.User,
            paymentbill_set=lambda: next(values),
            _quantity=2,
            _bulk_create=True,
        )

        assert list(one.paymentbill_set.all()) == [first]
        assert list(two.paymentbill_set.all()) == [second]

    @pytest.mark.parametrize("bills", [[], lambda: []])
    def test_empty_values_without_returned_keys(self, monkeypatch, bills):
        monkeypatch.setattr(
            type(connection.features), "can_return_rows_from_bulk_insert", False
        )

        baker.make(models.User, paymentbill_set=bills, _bulk_create=True)

        assert models.User.objects.count() == 1

    def test_entries_are_rolled_back_when_assigning_fails(self, monkeypatch):
        # Without the keys of the entries the bills can't point to them
        monkeypatch.setattr(
            type(connection.features), "can_return_rows_from_bulk_insert", False
        )
        bills = baker.make(models.PaymentBill, _quantity=2)
        users = models.User.objects.count()

        with pytest.raises(ValueError, match="needs to have a value for field"):
            baker.make(models.User, paymentbill_set=bills, _bulk_create=True)

        assert models.User.objects.count() == users


class TestBulkCreateManyToMany:
    def test_bulk_create_with_m2m(self):
        """Regression test for issue #477."""
        employees = baker.make(models.Person, _quantity=3)
        stores = baker.make(
            models.Store, employees=employees, _quantity=2, _bulk_create=True
        )

        assert models.Store.objects.count() == 2
        assert stores[0].employees.count() == 3
        assert stores[1].employees.count() == 3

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

    def test_sets_students_on_each_classroom(self, django_assert_num_queries):
        person = baker.make(models.Person)

        with django_assert_num_queries(11):
            baker.make(
                models.Classroom, students=[person], _quantity=10, _bulk_create=True
            )
        assert (
            list(models.Classroom.objects.values_list("students", flat=True))
            == [person.pk] * 10
        )

    def test_make_should_create_objects_using_reverse_name(
        self, django_assert_num_queries
    ):
        classroom = baker.make(models.Classroom)

        with django_assert_num_queries(21):
            baker.make(
                models.Person,
                classroom_set=[classroom],
                _quantity=10,
                _bulk_create=True,
            )
        assert (
            list(models.Person.objects.values_list("classroom", flat=True))
            == [classroom.pk] * 10
        )

    def test_make_using_reverse_name_with_related_query_name(self):
        store = baker.make(models.Store)

        people = baker.make(
            models.Person, employers=[store], _quantity=2, _bulk_create=True
        )
        for person in people:
            assert list(person.employers.all()) == [store]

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

    def test_m2m_callable_is_resolved_once_per_entry(self):
        first, second = baker.make(models.Person, _quantity=2)
        values = iter([[first], [second]])

        one, two = baker.make(
            models.Classroom,
            students=lambda: next(values),
            _quantity=2,
            _bulk_create=True,
        )

        assert list(one.students.all()) == [first]
        assert list(two.students.all()) == [second]

    def test_related_recipes_are_created_for_each_entry(self):
        classroom = Recipe(
            models.Classroom,
            students=related(
                Recipe(models.Person, name="Ann"), Recipe(models.Person, name="Bob")
            ),
        )

        classrooms = classroom.make(_quantity=2, _bulk_create=True)

        assert models.Person.objects.count() == 4
        for entry in classrooms:
            names = entry.students.order_by("name").values_list("name", flat=True)
            assert list(names) == ["Ann", "Bob"]

    def test_create_with_field_with_related_name(self, django_assert_num_queries):
        """Regression test for M2M fields that define an explicit related_name.

        Store.customers uses related_name="favorite_stores". This test ensures
        that bulk_create correctly populates the through table using the field's
        actual column names rather than the related_name attribute, which was
        the source of a TypeError in earlier versions.
        """
        person = baker.make(models.Person)

        with django_assert_num_queries(11):
            baker.make(
                models.Store, customers=[person], _quantity=10, _bulk_create=True
            )
        assert (
            list(models.Store.objects.values_list("customers", flat=True))
            == [person.pk] * 10
        )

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

        assert (
            list(models.HomeOwner.objects.values_list("home__dogs", flat=True))
            == [dog.pk] * 10
        )

    def test_callable_through_foreign_key_field(self):
        first, second = baker.make(models.Dog, _quantity=2)
        values = iter([[first], [second]])

        one, two = baker.make(
            models.HomeOwner,
            home__dogs=lambda: next(values),
            _quantity=2,
            _bulk_create=True,
        )

        assert list(one.home.dogs.all()) == [first]
        assert list(two.home.dogs.all()) == [second]
