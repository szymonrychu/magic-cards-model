"""The nightly's grouping of changed goldens."""

from scripts.golden_drift import differences


def test_a_changed_fields_list_names_what_was_added_and_other_keys_by_path():
    old = {"delta": {"fields_changed": ["a"]}, "recipe": {"index": 13}}
    new = {"delta": {"fields_changed": ["a", "turn_counts"]}, "recipe": {"index": 14}}
    assert differences(old, new) == ["delta.fields_changed +['turn_counts'] -[]", "recipe.index"]
