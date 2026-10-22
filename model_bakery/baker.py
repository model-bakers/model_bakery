import collections
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, nullcontext
from copy import copy
from dataclasses import (
    dataclass,
    field as dataclass_field,
)
from inspect import Parameter, signature
from os.path import dirname, join
from typing import (
    Any,
    Generic,
    cast,
    overload,
)

from django.apps import apps
from django.conf import settings
from django.core.exceptions import FieldDoesNotExist
from django.db import connections, router, transaction
from django.db.models import (
    AutoField,
    BooleanField,
    Field,
    FileField,
    ForeignKey,
    ManyToManyField,
    Model,
    OneToOneField,
    signals,
)
from django.db.models.fields import NOT_PROVIDED
from django.db.models.fields.proxy import OrderWrt
from django.db.models.fields.related import (
    ReverseManyToOneDescriptor as ForeignRelatedObjectsDescriptor,
)
from django.db.models.fields.related_descriptors import ReverseOneToOneDescriptor
from django.db.models.fields.reverse_related import (
    ForeignObjectRel,
    ManyToManyRel,
    ManyToOneRel,
    OneToOneRel,
)

from . import generators, random_gen
from ._types import M, NewM
from .content_types import BAKER_CONTENTTYPES
from .exceptions import (
    AmbiguousModelName,
    CustomBakerNotFound,
    InvalidCustomBaker,
    InvalidQuantityException,
    ModelNotFound,
    RecipeIteratorEmpty,
)
from .utils import (
    import_from_str,
    seq,
)

if BAKER_CONTENTTYPES:
    from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
    from django.contrib.contenttypes.models import ContentType

recipes = None

# FIXME: use pkg_resource
mock_file_jpeg = join(dirname(__file__), "mock_img.jpeg")
mock_file_txt = join(dirname(__file__), "mock_file.txt")

MAX_MANY_QUANTITY = 5

M2MValues = Iterable[Model]
M2MInput = M2MValues | Callable[[], M2MValues]

__all__ = [
    "Baker",
    "make",
    "prepare",
    "make_recipe",
    "prepare_recipe",
    "seed",
    "seq",
]


def _valid_quantity(quantity: str | int | None) -> bool:
    return quantity is not None and (not isinstance(quantity, int) or quantity < 1)


def _is_auto_datetime_field(field: Field) -> bool:
    return getattr(field, "auto_now_add", False) or getattr(field, "auto_now", False)


def seed(seed: int | float | str | bytes | bytearray | None) -> None:
    Baker.seed(seed)


@overload
def make(
    _model: str | type[M],
    _quantity: None = None,
    make_m2m: bool = False,
    _save_kwargs: dict[str, Any] | None = None,
    _refresh_after_create: bool = False,
    _create_files: bool = False,
    _using: str = "",
    _bulk_create: bool = False,
    _full_clean: bool = False,
    **attrs: Any,
) -> M: ...


@overload
def make(
    _model: str | type[M],
    _quantity: int,
    make_m2m: bool = False,
    _save_kwargs: dict[str, Any] | None = None,
    _refresh_after_create: bool = False,
    _create_files: bool = False,
    _using: str = "",
    _bulk_create: bool = False,
    _fill_optional: list[str] | bool = False,
    _full_clean: bool = False,
    **attrs: Any,
) -> list[M]: ...


def make(
    _model,
    _quantity: int | None = None,
    make_m2m: bool = False,
    _save_kwargs: dict[str, Any] | None = None,
    _refresh_after_create: bool = False,
    _create_files: bool = False,
    _using: str = "",
    _bulk_create: bool = False,
    _fill_optional: list[str] | bool = False,
    _full_clean: bool = False,
    **attrs: Any,
):
    """Create a persisted instance from a given model its associated models.

    Baker fills the fields with random values, or you can specify which
    fields you want to define its values by yourself.
    """
    _save_kwargs = _save_kwargs or {}
    attrs.update({"_fill_optional": _fill_optional})
    baker: Baker = Baker.create(
        _model, make_m2m=make_m2m, create_files=_create_files, _using=_using
    )
    if _valid_quantity(_quantity):
        raise InvalidQuantityException

    if _bulk_create:
        result = bulk_create(
            baker,
            _quantity or 1,
            _save_kwargs=_save_kwargs,
            _full_clean=_full_clean,
            **attrs,
        )
        return result if _quantity else result[0]

    full_clean_kwargs = {"_full_clean": True} if _full_clean else {}
    if _quantity:
        return [
            baker.make(
                _save_kwargs=_save_kwargs,
                _refresh_after_create=_refresh_after_create,
                **full_clean_kwargs,
                **attrs,
            )
            for _ in range(_quantity)
        ]

    return baker.make(
        _save_kwargs=_save_kwargs,
        _refresh_after_create=_refresh_after_create,
        **full_clean_kwargs,
        **attrs,
    )


@overload
def prepare(
    _model: str | type[M],
    _quantity: None = None,
    _save_related: bool = False,
    _using: str = "",
    _full_clean: bool = False,
    **attrs: Any,
) -> M: ...


@overload
def prepare(
    _model: str | type[M],
    _quantity: int,
    _save_related: bool = False,
    _using: str = "",
    _fill_optional: list[str] | bool = False,
    _full_clean: bool = False,
    **attrs: Any,
) -> list[M]: ...


def prepare(
    _model: str | type[M],
    _quantity: int | None = None,
    _save_related: bool = False,
    _using: str = "",
    _fill_optional: list[str] | bool = False,
    _full_clean: bool = False,
    **attrs: Any,
):
    """Create but do not persist an instance from a given model.

    Baker fills the fields with random values, or you can specify which
    fields you want to define its values by yourself.
    """
    attrs.update({"_fill_optional": _fill_optional})
    baker = Baker.create(_model, _using=_using)
    if _valid_quantity(_quantity):
        raise InvalidQuantityException

    full_clean_kwargs = {"_full_clean": True} if _full_clean else {}
    if _quantity:
        return [
            baker.prepare(_save_related=_save_related, **full_clean_kwargs, **attrs)
            for i in range(_quantity)
        ]

    return baker.prepare(_save_related=_save_related, **full_clean_kwargs, **attrs)


def _recipe(name: str) -> Any:
    app_name, recipe_name = name.rsplit(".", 1)
    try:
        module = apps.get_app_config(app_name).module
        pkg = module.__package__ if module else app_name
    except LookupError:
        pkg = app_name
    return import_from_str(".".join((pkg, "baker_recipes", recipe_name)))


def make_recipe(baker_recipe_name, _quantity=None, _using="", **new_attrs):
    return _recipe(baker_recipe_name).make(
        _quantity=_quantity, _using=_using, **new_attrs
    )


def prepare_recipe(
    baker_recipe_name, _quantity=None, _save_related=False, _using="", **new_attrs
):
    return _recipe(baker_recipe_name).prepare(
        _quantity=_quantity, _save_related=_save_related, _using=_using, **new_attrs
    )


class ModelFinder:
    """Encapsulates all the logic for finding a model to Baker."""

    _unique_models: dict[str, type[Model]] | None = None
    _ambiguous_models: list[str] | None = None

    def get_model(self, name: str) -> type[Model]:
        """Get a model.

        Args:
        name (str): A name on the form 'applabel.modelname' or 'modelname'

        Returns:
            object: a model class

        """
        try:
            if "." in name:
                app_label, model_name = name.split(".")
                model = apps.get_model(app_label, model_name)
            else:
                model = self.get_model_by_name(name)
        except LookupError:
            model = None

        if not model:
            raise ModelNotFound(f"Could not find model '{name.title()}'.")

        return model

    def get_model_by_name(self, name: str) -> type[Model] | None:
        """Get a model by name.

        If a model with that name exists in more than one app, raises
        AmbiguousModelName.
        """
        name = name.lower()

        if self._unique_models is None or self._ambiguous_models is None:
            self._populate()

        if name in cast(list, self._ambiguous_models):
            raise AmbiguousModelName(
                f"{name.title()} is a model in more than one app. "
                'Use the form "app.model".'
            )

        return cast(dict, self._unique_models).get(name)

    def _populate(self) -> None:
        """Cache models for faster self._get_model."""
        unique_models: dict[str, type[Model]] = {}
        ambiguous_models = []

        all_models = apps.all_models

        for app_model in all_models.values():
            for name, model in app_model.items():
                if name not in unique_models:
                    unique_models[name] = model
                else:
                    ambiguous_models.append(name)

        for name in ambiguous_models:
            unique_models.pop(name, None)

        self._ambiguous_models = ambiguous_models
        self._unique_models = unique_models


def is_iterator(value: Any) -> bool:
    return isinstance(value, collections.abc.Iterator)


def accepts_kwarg(callable_: Callable, name: str) -> bool:
    """Return whether callable_ can receive name as a keyword argument."""
    parameters = signature(callable_).parameters.values()
    return any(
        parameter.kind == Parameter.VAR_KEYWORD
        or parameter.kind != Parameter.POSITIONAL_ONLY
        and parameter.name == name
        for parameter in parameters
    )


def _custom_baker_class() -> type | None:
    """Return the specified custom baker class.

    Returns:
        object: The custom class is specified by BAKER_CUSTOM_CLASS in Django's
        settings, or None if no custom class is defined.

    """
    custom_class_string = getattr(settings, "BAKER_CUSTOM_CLASS", None)
    if custom_class_string is None:
        return None

    try:
        baker_class = import_from_str(custom_class_string)

        for required_function_name in ("make", "prepare"):
            if not hasattr(baker_class, required_function_name):
                raise InvalidCustomBaker(
                    f'Custom Baker classes must have a "{required_function_name}" function'
                )

        return baker_class
    except ImportError:
        raise CustomBakerNotFound(
            f"Could not find custom baker class '{custom_class_string}'"
        )


@dataclass
class _BakeState:
    model_attrs: dict[str, Any] = dataclass_field(default_factory=dict)
    iterator_attrs: dict[str, Iterator] = dataclass_field(default_factory=dict)
    rel_attrs: dict[str, Any] = dataclass_field(default_factory=dict)
    rel_fields: list[str] = dataclass_field(default_factory=list)
    m2m_dict: dict[str, M2MInput] = dataclass_field(default_factory=dict)
    fill_in_optional: list[str] | bool = False
    current_field: Field | None = None
    active: bool = False


class Baker(Generic[M]):
    SENTINEL = object()

    attr_mapping: dict[str, Any] = {}
    type_mapping: dict = {}

    _global_seed: object | int | float | str | bytes | bytearray | None = SENTINEL

    # Note: we're using one finder for all Baker instances to avoid
    # rebuilding the model cache for every make_* or prepare_* call.
    finder = ModelFinder()

    @classmethod
    def seed(cls, seed: int | float | str | bytes | bytearray | None) -> None:
        random_gen.baker_random.seed(seed)
        cls._global_seed = seed

    @classmethod
    def create(
        cls,
        _model: str | type[NewM],
        make_m2m: bool = False,
        create_files: bool = False,
        _using: str = "",
    ) -> "Baker[NewM]":
        """Create the baker class defined by the `BAKER_CUSTOM_CLASS` setting."""
        baker_class = _custom_baker_class() or cls
        return cast(type[Baker[NewM]], baker_class)(
            _model, make_m2m, create_files, _using=_using
        )

    def __init__(
        self,
        _model: str | type[M],
        make_m2m: bool = False,
        create_files: bool = False,
        _using: str = "",
    ) -> None:
        self.make_m2m = make_m2m
        self.create_files = create_files
        self._state = _BakeState()
        self._using = _using

        if isinstance(_model, str):
            self.model = cast(type[M], self.finder.get_model(_model))
        else:
            self.model = _model

        self.init_type_mapping()

    @property
    def model_attrs(self) -> dict[str, Any]:
        return self._state.model_attrs

    @model_attrs.setter
    def model_attrs(self, value: dict[str, Any]) -> None:
        self._state.model_attrs = value

    @property
    def iterator_attrs(self) -> dict[str, Iterator]:
        return self._state.iterator_attrs

    @iterator_attrs.setter
    def iterator_attrs(self, value: dict[str, Iterator]) -> None:
        self._state.iterator_attrs = value

    @property
    def rel_attrs(self) -> dict[str, Any]:
        return self._state.rel_attrs

    @rel_attrs.setter
    def rel_attrs(self, value: dict[str, Any]) -> None:
        self._state.rel_attrs = value

    @property
    def rel_fields(self) -> list[str]:
        return self._state.rel_fields

    @rel_fields.setter
    def rel_fields(self, value: list[str]) -> None:
        self._state.rel_fields = value

    @property
    def m2m_dict(self) -> dict[str, M2MInput]:
        return self._state.m2m_dict

    @m2m_dict.setter
    def m2m_dict(self, value: dict[str, M2MInput]) -> None:
        self._state.m2m_dict = value

    @property
    def fill_in_optional(self) -> list[str] | bool:
        return self._state.fill_in_optional

    @fill_in_optional.setter
    def fill_in_optional(self, value: list[str] | bool) -> None:
        self._state.fill_in_optional = value

    def init_type_mapping(self) -> None:
        self.type_mapping = generators.get_type_mapping()
        generators_from_settings = getattr(settings, "BAKER_CUSTOM_FIELDS_GEN", {})
        for k, v in generators_from_settings.items():
            field_class = import_from_str(k)
            generator = import_from_str(v)
            self.type_mapping[field_class] = generator

    def make(
        self,
        _save_kwargs: dict[str, Any] | None = None,
        _refresh_after_create: bool = False,
        _from_manager=None,
        _fill_optional: list[str] | bool = False,
        _full_clean: bool = False,
        **attrs: Any,
    ):
        """Create and persist an instance of the model associated with Baker instance."""
        params = {
            "commit": True,
            "commit_related": True,
            "_save_kwargs": _save_kwargs,
            "_refresh_after_create": _refresh_after_create,
            "_from_manager": _from_manager,
            "_fill_optional": _fill_optional,
            "_full_clean": _full_clean,
        }
        params.update(attrs)
        return self._make(**params)

    def prepare(
        self,
        _save_related=False,
        _fill_optional: list[str] | bool = False,
        _full_clean: bool = False,
        **attrs: Any,
    ) -> M:
        """Create, but do not persist, an instance of the associated model."""
        params = {
            "commit": False,
            "commit_related": _save_related,
            "_fill_optional": _fill_optional,
            "_full_clean": _full_clean,
        }
        params.update(attrs)
        return self._make(**params)

    def get_fields(self) -> tuple[Any, ...]:
        return (
            *self.model._meta.fields,
            *self.model._meta.many_to_many,
            *self.model._meta.private_fields,
        )

    @contextmanager
    def _object_state(self) -> Iterator[None]:
        # Only _make owns this scope; public wrappers run outside it.
        # Keep completed outermost state for ordinary post-super inspection.
        previous = self._state
        self._state = _BakeState(active=True)
        completed = False
        try:
            yield
            completed = True
        finally:
            self._state.current_field = None
            self._state.active = False
            if previous.active or not completed:
                self._state = previous

    def _make(  # noqa: C901
        self,
        commit=True,
        commit_related=True,
        _save_kwargs=None,
        _refresh_after_create=False,
        _from_manager=None,
        _full_clean=False,
        **attrs: Any,
    ) -> M:
        with self._object_state():
            _save_kwargs = _save_kwargs or {}
            if self._using:
                _save_kwargs["using"] = self._using

            self._clean_attrs(attrs)
            generate_value_kwargs = (
                {"_full_clean": True}
                if _full_clean and accepts_kwarg(self.generate_value, "_full_clean")
                else {}
            )
            for field in self.get_fields():
                field = _field_with_context(
                    field, self._using, self._fill_optional(field)
                )
                self._state.current_field = field
                if self._skip_field(field):
                    continue

                field_name = cast(str, field.name)
                if isinstance(field, ManyToManyField):
                    if field_name not in self.model_attrs:
                        self.m2m_dict[field_name] = self.m2m_value(field)
                    else:
                        if field_name in self.iterator_attrs:
                            self.model_attrs[field_name] = [
                                next(self.iterator_attrs[field_name])
                            ]
                        else:
                            self.m2m_dict[field_name] = self.model_attrs.pop(field_name)
                # is an _id relation that has a sequence defined
                elif (
                    isinstance(field, (OneToOneField, ForeignKey))
                    and hasattr(field, "attname")
                    and field.attname in self.iterator_attrs
                ):
                    self.model_attrs[field.attname] = next(
                        self.iterator_attrs[field.attname]
                    )
                elif field_name not in self.model_attrs:
                    if (
                        not isinstance(field, ForeignKey)
                        or hasattr(field, "attname")
                        and field.attname not in self.model_attrs
                    ):
                        value = self.generate_value(
                            field,
                            commit_related,
                            **generate_value_kwargs,
                        )
                        # A field default for a forward relation is a raw pk, not a
                        # model instance, so it must be assigned via attname (e.g.
                        # "related_id") instead of name (e.g. "related"), which
                        # Django's descriptor would reject as not being an instance.
                        if (
                            isinstance(field, (OneToOneField, ForeignKey))
                            and hasattr(field, "attname")
                            and not isinstance(value, Model)
                        ):
                            self.model_attrs[field.attname] = value
                        else:
                            self.model_attrs[field_name] = value
                elif callable(self.model_attrs[field_name]):
                    self.model_attrs[field_name] = self.model_attrs[field_name]()
                elif field_name in self.iterator_attrs:
                    try:
                        self.model_attrs[field_name] = next(
                            self.iterator_attrs[field_name]
                        )
                    except StopIteration:
                        raise RecipeIteratorEmpty(f"{field_name} iterator is empty.")

            instance = self.instance(
                self.model_attrs,
                _commit=commit,
                _from_manager=_from_manager,
                _save_kwargs=_save_kwargs,
                _full_clean=_full_clean,
            )
            if commit:
                for related in self.model._meta.related_objects:
                    self.create_by_related_name(instance, related)

            if _refresh_after_create:
                instance.refresh_from_db()

            return instance

    def m2m_value(self, field: ManyToManyField) -> list[Any]:
        if field.name in self.rel_fields:
            return self.generate_value(field)
        if not self.make_m2m or field.null and not field.fill_optional:
            return []
        return self.generate_value(field)

    def _classify_attrs(
        self, attrs: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Partition ``attrs`` into reverse-FK, reverse-one-to-one, auto-now, and GFK groups.

        Pure logic, no database access: normalizes the model's field descriptors
        to their backing fields and routes entries that cannot be passed straight
        to the model constructor. Reverse one-to-many, reverse-one-to-one, and
        generic-foreign-key entries are *popped* out of ``attrs`` (they are applied
        after the instance exists); auto-now entries are *copied* out (the value is
        also kept on ``attrs`` and re-applied via an UPDATE after save, since Django
        overwrites ``auto_now``/``auto_now_add`` fields on save).

        Returns ``(one_to_many_keys, reverse_one_to_one_keys, auto_now_keys,
        generic_foreign_keys)``.
        """
        one_to_many_keys = {}
        reverse_one_to_one_keys = {}
        auto_now_keys = {}
        generic_foreign_keys = {}

        for name in tuple(attrs):
            descriptor = getattr(self.model, name, None)

            if descriptor is None:
                continue

            if isinstance(descriptor, ForeignRelatedObjectsDescriptor):
                one_to_many_keys[name] = attrs.pop(name)
            elif isinstance(descriptor, ReverseOneToOneDescriptor):
                reverse_one_to_one_keys[name] = attrs.pop(name)

            field = getattr(descriptor, "field", descriptor)
            if _is_auto_datetime_field(field):
                auto_now_keys[name] = attrs[name]

            if BAKER_CONTENTTYPES and isinstance(field, GenericForeignKey):
                generic_foreign_keys[name] = {
                    "value": attrs.pop(name),
                    "content_type_field": field.ct_field,
                    "object_id_field": field.fk_field,
                    "for_concrete_model": field.for_concrete_model,
                }

        return (
            one_to_many_keys,
            reverse_one_to_one_keys,
            auto_now_keys,
            generic_foreign_keys,
        )

    def instance(
        self,
        attrs: dict[str, Any],
        _commit,
        _save_kwargs,
        _from_manager,
        _full_clean=False,
    ) -> M:
        (
            one_to_many_keys,
            reverse_one_to_one_keys,
            auto_now_keys,
            generic_foreign_keys,
        ) = self._classify_attrs(attrs)

        instance = self.model(**attrs)
        if using := _save_kwargs.get("using"):
            instance._state.db = using

        self._handle_generic_foreign_keys(
            instance, generic_foreign_keys, commit=_commit
        )

        # Connect reverse one-to-one relations in memory both for make()
        # (where they are also saved below) and for prepare() (where the
        # supplied related object must be wired to the unsaved instance).
        resolved_reverse_one_to_one = self._resolve_reverse_one_to_one(
            instance, reverse_one_to_one_keys, _commit=_commit
        )
        for key, value in resolved_reverse_one_to_one.items():
            setattr(instance, key, value)

        if _full_clean:
            instance.full_clean()

        if _commit:
            with (
                transaction.atomic(
                    using=_save_kwargs.get("using")
                    or router.db_for_write(self.model, instance=instance)
                )
                if reverse_one_to_one_keys
                else nullcontext()
            ):
                instance.save(**_save_kwargs)
                self._handle_one_to_many(instance, one_to_many_keys)
                self._save_reverse_one_to_one(
                    instance, reverse_one_to_one_keys, _full_clean=_full_clean
                )
            self._handle_m2m(instance)
            self._handle_auto_now(instance, auto_now_keys)

            if _from_manager:
                # Fetch the instance using the given Manager, e.g.
                # 'objects'. This will ensure any additional code
                # within its get_queryset() method (e.g. annotations)
                # is run.
                manager = getattr(self.model, _from_manager)
                instance = cast(M, manager.get(pk=instance.pk))

        return instance

    def create_by_related_name(
        self, instance: Model, related: ManyToOneRel | OneToOneRel
    ) -> None:
        rel_name = related.get_accessor_name()
        if not rel_name or rel_name not in self.rel_fields:
            return

        kwargs = filter_rel_attrs(rel_name, **self.rel_attrs)
        kwargs[related.field.name] = instance

        make(related.field.model, **kwargs)

    def _clean_attrs(self, attrs: dict[str, Any]) -> None:
        def is_rel_field(x: str):
            return "__" in x

        self.fill_in_optional = attrs.pop("_fill_optional", False)
        # error for non existing fields
        if isinstance(self.fill_in_optional, (tuple, list, set)):
            # parents and relations
            wrong_fields = set(self.fill_in_optional) - {
                f.name for f in self.get_fields()
            }
            if wrong_fields:
                raise AttributeError(
                    f"_fill_optional field(s) {list(wrong_fields)} are not "
                    f"related to model {self.model.__name__}"
                )

        self.iterator_attrs = {
            k: v for k, v in attrs.items() if isinstance(v, collections.abc.Iterator)
        }
        self.model_attrs = {k: v for k, v in attrs.items() if not is_rel_field(k)}
        self.rel_attrs = {k: v for k, v in attrs.items() if is_rel_field(k)}
        self.rel_fields = [x.split("__")[0] for x in self.rel_attrs if is_rel_field(x)]

    def _fill_optional(self, field: Field) -> bool:
        optional = self.fill_in_optional
        return optional if isinstance(optional, bool) else field.name in optional

    def _skip_field(self, field: Field) -> bool:  # noqa: C901
        # check for fill optional argument
        fill_optional = self._fill_optional(field)
        field.fill_optional = fill_optional

        if isinstance(field, FileField) and not self.create_files:
            return True

        # Don't Skip related _id fields defined in the iterator attributes
        if (
            isinstance(field, (OneToOneField, ForeignKey))
            and hasattr(field, "attname")
            and field.attname in self.iterator_attrs
        ):
            return False
        if isinstance(field, AutoField) and field.name in self.iterator_attrs:
            return False

        # Skip links to parent so parent is not created twice.
        if isinstance(field, OneToOneField) and self._remote_field(field).parent_link:
            return True

        # Skip reverse relations (ManyToOneRel, OneToOneRel, ManyToManyRel)
        # These are handled separately in create_by_related_name
        if isinstance(field, ForeignObjectRel):
            return True

        other_fields_to_skip: list[type] = [
            AutoField,
            OrderWrt,
        ]

        if BAKER_CONTENTTYPES:
            other_fields_to_skip.extend(
                cast(list[type], [GenericRelation, GenericForeignKey])
            )

        if isinstance(field, tuple(other_fields_to_skip)):
            return True

        if all(  # noqa: SIM102
            [
                field.name not in self.model_attrs,
                field.name not in self.rel_fields,
                field.name not in self.attr_mapping,
            ]
        ):
            # Django is quirky in that BooleanFields are always "blank",
            # but have no default.
            if not fill_optional and (
                not issubclass(field.__class__, Field)
                or field.has_default()
                or (field.blank and not isinstance(field, BooleanField))
            ):
                return True

        if field.name not in self.model_attrs:  # noqa: SIM102
            if field.name not in self.rel_fields and (not fill_optional and field.null):
                return True

        return False

    def _handle_auto_now(self, instance: Model, attrs: dict[str, Any]):
        if not attrs:
            return

        # use .update() to force update auto_now fields
        manager = instance.__class__._base_manager
        db = self._using or instance._state.db
        if db:
            manager = manager.using(db)
        manager.filter(pk=instance.pk).update(**attrs)

        # to make the resulting instance has the specified values
        for k, v in attrs.items():
            setattr(instance, k, v)

    def _handle_one_to_many(self, instance: Model, attrs: dict[str, Any]):
        """Handle reverse one-to-many relationships.

        For related() callables, automatically injects the parent instance
        to the FK field to avoid duplicate creation via foreign_key() in child recipes.
        """
        import types

        from .recipe import related

        for key, values in attrs.items():
            manager = getattr(instance, key)

            if callable(values):
                if (
                    isinstance(values, types.MethodType)
                    and isinstance(values.__self__, related)
                    and hasattr(manager, "field")
                ):
                    fk_field_name = manager.field.name
                    values = values(**{fk_field_name: instance})
                else:
                    values = values()

            for value in values:
                # Django will handle any operation to persist nested non-persisted FK because
                # save doesn't do so and, thus, raises constraint errors. That's why save()
                # only gets called if the object doesn't have a pk and also doesn't hold fk
                # pointers.
                fks = any(
                    fk
                    for fk in value._meta.fields
                    if isinstance(fk, (ForeignKey, OneToOneField))
                )
                if not value.pk and not fks:
                    value.save()

            try:
                manager.set(values, bulk=False, clear=True)
            except TypeError:
                # for many-to-many relationships the bulk keyword argument doesn't exist
                manager.set(values, clear=True)

    def _resolve_reverse_one_to_one(
        self, instance: Model, attrs: dict[str, Any], _commit: bool
    ) -> dict[str, Model]:
        """Resolve inputs, deferring recipe creation until the parent is saved."""
        from .recipe import _ReverseOneToOneRecipe

        resolved: dict[str, Model] = {}
        for key, value in attrs.items():
            if isinstance(value, _ReverseOneToOneRecipe):
                if _commit:
                    continue
                descriptor = getattr(self.model, key)
                value = value.recipe.prepare(
                    _using=self._using,
                    _save_related=True,
                    **{**value.attrs, descriptor.related.field.name: instance},
                )
            elif callable(value):
                value = value()
            if is_iterator(value):
                try:
                    value = next(value)
                except StopIteration:
                    raise RecipeIteratorEmpty(f"{key} iterator is empty.")
            if value is not None:
                resolved[key] = value
        return resolved

    def _save_reverse_one_to_one(
        self, instance: Model, attrs: dict[str, Any], _full_clean: bool = False
    ) -> None:
        from .recipe import _ReverseOneToOneRecipe

        save_kwargs = {"using": self._using} if self._using else {}
        for key, value in attrs.items():
            descriptor = getattr(self.model, key)
            if isinstance(value, _ReverseOneToOneRecipe):
                recipe_attrs = {**value.attrs, descriptor.related.field.name: instance}
                if _full_clean:
                    recipe_attrs["_full_clean"] = True
                value = value.recipe.make(_using=self._using, **recipe_attrs)
                setattr(instance, key, value)
                continue
            # Read resolved values without consuming callables or iterators again.
            value = descriptor.related.get_cached_value(instance, default=None)
            if value is not None:
                # The parent's PK may only have become available after bulk_create().
                setattr(instance, key, value)
                _save_related_objs(
                    type(value), [value], _using=self._using, _full_clean=_full_clean
                )
                if _full_clean and value._state.adding:
                    value.full_clean()
                value.save(**save_kwargs)

    def _handle_m2m(self, instance: Model):
        for key, values in self.m2m_dict.items():
            if callable(values):
                values = cast(Callable[[], M2MValues], values)()

            for value in values:
                if not value.pk:
                    value.save()
            m2m_relation = getattr(instance, key)
            through_model = m2m_relation.through

            # using related manager to fire m2m_changed signal
            if through_model._meta.auto_created:
                m2m_relation.add(*values)
            else:
                for value in values:
                    base_kwargs = {
                        m2m_relation.source_field_name: instance,
                        m2m_relation.target_field_name: value,
                    }
                    make(  # ty: ignore[no-matching-overload]
                        cast(type[Model], through_model),
                        _using=self._using,
                        **base_kwargs,
                    )

    def _handle_generic_foreign_keys(
        self, instance: Model, attrs: dict[str, Any], commit: bool = True
    ):
        """Set content type and object id for GenericForeignKey fields."""
        for field_name, data in attrs.items():
            ct_field_name = data["content_type_field"]
            oid_field_name = data["object_id_field"]
            value = data["value"]
            if callable(value):
                value = value()
            if is_iterator(value):
                value = next(value)
            if value is None:
                # when GFK is None, we should try to set the content type and object id to None
                content_type_field = instance._meta.get_field(ct_field_name)
                object_id_field = instance._meta.get_field(oid_field_name)
                if content_type_field.null:
                    setattr(instance, ct_field_name, None)
                if object_id_field.null:
                    setattr(instance, oid_field_name, None)
            else:
                if commit:
                    setattr(instance, field_name, value)
                    setattr(
                        instance,
                        ct_field_name,
                        ContentType.objects.get_for_model(
                            value, for_concrete_model=data["for_concrete_model"]
                        ),
                    )
                else:
                    # prepare mode - create unsaved ContentType to avoid DB access.
                    # We deliberately skip setting content_object via the GFK descriptor
                    # because GenericForeignKey.__set__ calls ContentType.objects.get_for_model().
                    # As a result, instance.content_object will return None (the GFK descriptor
                    # requires a saved ContentType with pk to resolve the related object).
                    model_for_ct = (
                        value._meta.concrete_model
                        if data["for_concrete_model"]
                        else value.__class__
                    )
                    ct = ContentType(
                        app_label=model_for_ct._meta.app_label,
                        model=model_for_ct._meta.model_name,
                    )
                    setattr(instance, ct_field_name, ct)
                setattr(instance, oid_field_name, value.pk)

    def _remote_field(
        self, field: ForeignKey | OneToOneField
    ) -> OneToOneRel | ManyToOneRel:
        return cast(OneToOneRel | ManyToOneRel, field.remote_field)

    def generate_value(  # noqa: C901
        self, field: Field, commit: bool = True, _full_clean: bool = False
    ) -> Any:
        """Call the associated generator with a field passing all required args.

        Generator Resolution Precedence Order:
        -- `field.default` - model field default value, unless explicitly overwritten during baking
        -- `field.db_default` - model field db default value, unless explicitly overwritten
        -- `attr_mapping` - mapping per attribute name
        -- `choices` -- mapping from available field choices
        -- `type_mapping` - mapping from user defined type associated generators
        -- `default_mapping` - mapping from pre-defined type associated
           generators

        `attr_mapping` and `type_mapping` can be defined easily overwriting the
        model.
        """
        is_content_type_fk = False
        is_generic_fk = False
        if BAKER_CONTENTTYPES:
            is_content_type_fk = isinstance(field, ForeignKey) and issubclass(
                self._remote_field(field).model, ContentType
            )
            is_generic_fk = isinstance(field, GenericForeignKey)
        if is_generic_fk:
            generator = self.type_mapping[GenericForeignKey]
        # we only use default unless the field is overwritten in `self.rel_fields`
        elif field.has_default() and field.name not in self.rel_fields:
            if callable(field.default):
                return field.default()
            return field.default
        elif getattr(field, "db_default", NOT_PROVIDED) != NOT_PROVIDED:
            return field.db_default
        elif field.name in self.attr_mapping:
            generator = self.attr_mapping[field.name]
        elif field.choices:
            generator = random_gen.gen_from_choices(
                field.choices, nullable=field.null, blankable=field.blank
            )
        elif is_content_type_fk:
            generator = self.type_mapping[ContentType]
        elif gen := generators.get(field.__class__):
            generator = gen
        elif field.__class__ in self.type_mapping:
            generator = self.type_mapping[field.__class__]
        else:
            raise TypeError(
                f"field {field.name} type {field.__class__} is not supported by baker."
            )

        # attributes like max_length, decimal_places are taken into account when
        # generating the value.
        # Reuse the field passed to hooks; direct calls still need their own copy.
        if field is not self._state.current_field:
            field = _field_with_context(field, self._using, self._fill_optional(field))
        field._using = self._using
        generator_attrs = get_required_values(generator, field)

        if field.name in self.rel_fields:
            generator_attrs.update(filter_rel_attrs(field.name, **self.rel_attrs))

        if (
            field.__class__ in (ForeignKey, OneToOneField, ManyToManyField)
            and not is_content_type_fk
        ):
            # create files also on related models if required
            generator_attrs["_create_files"] = self.create_files
            if _full_clean:
                generator_attrs["_full_clean"] = True

        if not commit:
            generator = getattr(generator, "prepare", generator)

        return generator(**generator_attrs)


def _field_with_context(field: Field, using: str, fill_optional: bool) -> Field:
    # Hooks and generator callbacks can read context without changing model metadata.
    field = copy(field)
    field._using = using
    field.fill_optional = fill_optional
    return field


def get_required_values(
    generator: Callable, field: Field
) -> dict[str, bool | int | str | list[Callable]]:
    """Get required values for a generator from the field.

    If required value is a function, calls it with field as argument. If
    required value is a string, simply fetch the value from the field
    and return.
    """
    required_values = {}  # type: dict[str, Any]
    for item in cast(Iterable[Any], getattr(generator, "required", ())):
        if callable(item):  # baker can deal with the nasty hacking too!
            key, value = item(field)
            required_values[key] = value

        elif isinstance(item, str):
            required_values[item] = getattr(field, item)

        else:
            raise ValueError(
                f"Required value '{item}' is of wrong type. Don't make baker sad."
            )

    return required_values


def filter_rel_attrs(field_name: str, **rel_attrs) -> dict[str, Any]:
    clean_dict = {}

    for k, v in rel_attrs.items():
        if k.startswith(f"{field_name}__"):
            splitted_key = k.split("__")
            key = "__".join(splitted_key[1:])
            clean_dict[key] = v
        else:
            clean_dict[k] = v

    return clean_dict


def _save_related_objs(model, objects, _using=None, _full_clean=False) -> None:
    """Recursively save all related foreign keys for each entry."""
    fk_fields = [
        f for f in model._meta.fields if isinstance(f, (OneToOneField, ForeignKey))
    ]

    for fk in fk_fields:
        fk_targets = []
        for obj in objects:
            fk_obj = getattr(obj, fk.name, None)
            if fk_obj is None:
                continue
            # For a PK of 0 or "", only a prepared instance needs save().
            if not fk_obj._is_pk_set() or (fk_obj._state.adding and not fk_obj.pk):
                fk_targets.append((obj, fk_obj))

        if fk_targets:
            # The same unsaved object may be shared by several entries.
            fk_objects = list({id(fk_obj): fk_obj for _, fk_obj in fk_targets}.values())
            _save_related_objs(
                fk.related_model,
                fk_objects,
                _using=_using,
                _full_clean=_full_clean,
            )
            if _using:
                for fk_obj in fk_objects:
                    fk_obj._state.db = _using
            _insert_objs(fk.related_model, fk_objects, _using, _full_clean)
            for obj, fk_obj in fk_targets:
                setattr(obj, fk.name, fk_obj)


def _insert_objs(model, objects, _using=None, _full_clean=False) -> None:
    # Recursion may have saved some targets. Keep new instances and loaded
    # instances whose primary key was cleared.
    objects = [obj for obj in objects if obj._state.adding or not obj._is_pk_set()]
    if not _full_clean and (db := _bulk_insert_db(model, objects, _using)):
        model._base_manager.using(db).bulk_create(objects)
        return

    # Validate immediately before saving so validate_unique() sees earlier rows.
    save_kwargs = {"using": _using} if _using else {}
    for obj in objects:
        if _full_clean:
            obj.full_clean()
        obj.save(**save_kwargs)


def _bulk_insert_db(model, objects, using) -> str | None:
    """Return a shared database alias if the related objects can be batched."""
    # Batching one object saves no queries and skips its save() hook.
    if (
        len(objects) < 2
        or model.save is not Model.save
        or model._meta.parents
        or model._meta.order_with_respect_to
        or signals.pre_save.has_listeners(model)
        or signals.post_save.has_listeners(model)
        # A preset PK may refer to an existing row that save() would update.
        or any(type(obj) is not model or obj._is_pk_set() for obj in objects)
    ):
        return None

    if not using:
        dbs = {router.db_for_write(model, instance=obj) for obj in objects}
        if len(dbs) != 1:
            return None
        using = dbs.pop()
    return (
        using if connections[using].features.can_return_rows_from_bulk_insert else None
    )


def bulk_create(  # noqa: C901
    baker: Baker[M], quantity: int, _full_clean: bool = False, **kwargs
) -> list[M]:
    """Bulk create entries after saving their related objects in batches when possible."""
    from .recipe import _ReverseOneToOneRecipe

    reverse_one_to_one_attrs = {
        key: value
        for key, value in kwargs.items()
        if isinstance(getattr(baker.model, key, None), ReverseOneToOneDescriptor)
    }
    # Deferred recipes need persisted parents before their make() calls can run.
    prepare_kwargs = {
        key: value
        for key, value in kwargs.items()
        if not isinstance(value, _ReverseOneToOneRecipe)
    }
    # Create a list of entries by calling the prepare method of the Baker instance
    # quantity number of times, passing in the additional keyword arguments
    entries = [
        baker.prepare(
            **prepare_kwargs,
        )
        for _ in range(quantity)
    ]

    # Use the desired database to create the entries
    if baker._using:
        manager = baker.model._base_manager.using(baker._using)
    else:
        manager = baker.model._base_manager

    with (
        transaction.atomic(using=baker._using or router.db_for_write(baker.model))
        if _full_clean or reverse_one_to_one_attrs
        else nullcontext()
    ):
        _save_related_objs(
            baker.model, entries, _using=baker._using, _full_clean=_full_clean
        )
        if _full_clean:
            for entry in entries:
                entry.full_clean()
        created_entries = manager.bulk_create(entries)
        for entry in created_entries:
            baker._save_reverse_one_to_one(
                entry, reverse_one_to_one_attrs, _full_clean=_full_clean
            )

    for entry in created_entries:
        # set many-to-many relations from kwargs
        for field in baker.model._meta.many_to_many:
            if field.name in kwargs:
                through_model = getattr(entry, field.name).through
                through_model.objects.using(baker._using or None).bulk_create(
                    [
                        through_model(
                            **{
                                field.m2m_field_name(): entry,
                                field.m2m_reverse_field_name(): obj,
                            }
                        )
                        for obj in kwargs[field.name]
                    ]
                )

        # set many-to-many relations that are specified using related name from kwargs
        for field in baker.model._meta.get_fields():
            if isinstance(field, ManyToManyRel):
                reverse_relation_name = field.get_accessor_name()
                if reverse_relation_name in kwargs:
                    values = kwargs[reverse_relation_name]
                    getattr(entry, reverse_relation_name).set(
                        values() if callable(values) else values
                    )

    # set M2M on FK-related objects (e.g. `home__dogs=[dog]`)
    # `_handle_m2m()` is skipped during `prepare()` since `commit=False`,
    # and `_save_related_objs()` only persists FK rows without touching M2M.
    for kwarg_key, kwarg_value in kwargs.items():
        if "__" not in kwarg_key:
            continue
        fk_field_name, m2m_field_name = kwarg_key.split("__", 1)
        if "__" in m2m_field_name:
            continue  # only handle one level of nesting
        try:
            fk_field = baker.model._meta.get_field(fk_field_name)
        except FieldDoesNotExist:
            continue
        if not isinstance(fk_field, (ForeignKey, OneToOneField)):
            continue
        try:
            related_m2m = fk_field.related_model._meta.get_field(m2m_field_name)
        except FieldDoesNotExist:
            continue
        if not isinstance(related_m2m, ManyToManyField):
            continue
        # skip custom through models — .set() requires an auto-created through table;
        # custom through models have extra required fields baker cannot populate here
        through_model = related_m2m.remote_field.through
        if not through_model._meta.auto_created:
            continue
        through_rows = []
        for entry in created_entries:
            fk_obj = getattr(entry, fk_field_name, None)
            if fk_obj is not None:
                through_rows.extend(
                    through_model(
                        **{
                            related_m2m.m2m_field_name(): fk_obj,
                            related_m2m.m2m_reverse_field_name(): obj,
                        }
                    )
                    for obj in kwarg_value
                )
        if through_rows:
            through_model.objects.using(baker._using or None).bulk_create(through_rows)

    return created_entries
