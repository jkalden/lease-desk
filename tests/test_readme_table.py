"""The numbers in README.md come from the published runs, not from a keyboard."""

from eval import readme_table


def test_readme_matches_published_runs():
    assert readme_table.main(["--check"]) == 0


def test_update_only_touches_the_marked_block():
    text = f"intro\n{readme_table.START}\nold\n{readme_table.END}\noutro\n"
    new = readme_table.updated_readme(text, "| table |")
    assert new == f"intro\n{readme_table.START}\n| table |\n{readme_table.END}\noutro\n"
