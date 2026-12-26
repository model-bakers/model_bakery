import warnings
from unittest.mock import patch

import pytest

from model_bakery import random_gen


@pytest.mark.parametrize(
    "nullable, blankable, expected",
    [
        (True, True, [None, "", "A"]),
        (False, True, ["", "A"]),
        (True, False, [None, "A"]),
        (False, False, ["A"]),
    ],
)
def test_choices_filter_null_and_blank_independently(nullable, blankable, expected):
    choices = [(None, "none"), ("", "empty"), ("A", "a")]
    generate = random_gen.gen_from_choices(
        choices, nullable=nullable, blankable=blankable
    )
    for selected in expected:
        with patch.object(
            random_gen.baker_random, "choice", return_value=selected
        ) as choose:
            assert generate() == selected
        choose.assert_called_once_with(expected)


@pytest.mark.parametrize(
    "nullable, blankable, expected",
    [
        (True, True, [None, "", 0, "A"]),
        (False, True, ["", 0, "A"]),
        (True, False, [None, 0, "A"]),
        (False, False, [0, "A"]),
    ],
)
def test_grouped_choices_filter_null_and_blank(nullable, blankable, expected):
    choices = [("Group", [(None, "none"), ("", "empty"), (0, "zero"), ("A", "a")])]
    generate = random_gen.gen_from_choices(
        choices, nullable=nullable, blankable=blankable
    )
    with patch.object(random_gen.baker_random, "choice", return_value="A") as choose:
        generate()
    choose.assert_called_once_with(expected)


@pytest.mark.parametrize(
    "generate, minimum, maximum",
    [
        (random_gen.gen_small_integer, -32768, 32767),
        (random_gen.gen_regular_integer, -2147483648, 2147483647),
        (random_gen.gen_big_integer, -9223372036854775808, 9223372036854775807),
        (random_gen.gen_positive_small_integer, 0, 32767),
        (random_gen.gen_positive_integer, 0, 2147483647),
        (random_gen.gen_positive_big_integer, 0, 9223372036854775807),
        (random_gen.gen_small_auto_field, 1, 32767),
        (random_gen.gen_auto_field, 1, 2147483647),
        (random_gen.gen_big_auto_field, 1, 9223372036854775807),
    ],
)
def test_integer_generator_uses_field_bounds(generate, minimum, maximum):
    with patch.object(
        random_gen.baker_random, "randint", return_value=minimum
    ) as randint:
        assert generate() == minimum
    randint.assert_called_once_with(minimum, maximum)


@pytest.mark.parametrize(
    "generate", [random_gen.gen_regular_integer, random_gen.gen_positive_small_integer]
)
def test_custom_bounds_override_field_bounds(generate):
    assert generate(min_int=12, max_int=12) == 12


def test_gen_integer_warns_about_default_bounds():
    with pytest.warns(
        DeprecationWarning, match="gen_integer.*overflow"
    ) as warnings_seen:
        assert isinstance(random_gen.gen_integer(), int)
    assert "gen_positive_small_integer()" in str(warnings_seen[0].message)


def test_gen_integer_accepts_explicit_bounds_without_warning():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert 1 <= random_gen.gen_integer(min_int=1, max_int=100) <= 100


@pytest.mark.parametrize("max_length", range(11, 25))
def test_gen_url_respects_small_max_length(max_length):
    from django.core.validators import URLValidator

    url = random_gen.gen_url(max_length)
    assert len(url) <= max_length
    URLValidator()(url)


@pytest.mark.parametrize("max_length", range(6, 25))
def test_gen_email_respects_small_max_length(max_length):
    from django.core.validators import validate_email

    email = random_gen.gen_email(max_length)
    assert len(email) <= max_length
    validate_email(email)


def test_gen_url_and_email_below_shortest_valid_length():
    # No valid URL/email fits in fewer characters, so the generators
    # return the shortest valid value instead of a longer one.
    assert len(random_gen.gen_url(10)) == 11
    assert len(random_gen.gen_email(5)) == 6
