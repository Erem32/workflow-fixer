"""What the small bash reader says about a script. It says "unclear" when it doesn't know."""

import pytest

from workflow_fixer.repair.bash_files import Unclear, runs_it, spots, unclear


def _why(script: str, name: str = "r.txt") -> str | None:
    return runs_it(script, spots(script), script.index(name))


@pytest.mark.parametrize(
    "script",
    [
        "cat r.txt",
        "if grep -q x r.txt; then echo y; fi",
        "while read -r l; do echo $l; done < r.txt",
        "A=1 cat r.txt",
        "true && wc -l r.txt 2>&1 | sort",
        'n="$(cat r.txt)"',
        'bash scripts/x.sh "$(cat r.txt)"',
        "bash scripts/x.sh r.txt",
        "./x/y.sh r.txt",
        "gh pr comment 1 --body-file r.txt",
        'gh issue comment "$(cat r.txt)" --body x',
        '[ -s "r.txt" ]',
        "# a comment\ncat r.txt",
        'echo "it\'s" r.txt',
    ],
)
def test_a_file_that_is_only_read(script: str) -> None:
    assert unclear(script) is None
    assert _why(script) is None


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ("r.txt", "it is run as a command"),
        ("true && r.txt", "it is run as a command"),
        ("if r.txt; then echo; fi", "it is run as a command"),
        ("bash r.txt", "`bash` runs it"),
        ('bash "r.txt"', "`bash` runs it"),
        ("bash -x r.txt", "`bash` runs it"),
        ("python3 -m r.txt", "`python3` runs it"),
        ("$(cat r.txt) x", "its content is run as a command"),
        ('bash -c "$(cat r.txt)"', "its content goes to a command: `bash` runs it"),
        ('bash "$(cat r.txt)"', "its content goes to a command: `bash` runs it"),
        (
            'nice bash -c "$(cat r.txt)"',
            "its content goes to a command: `nice` may do more with it than read it",
        ),
        (
            'echo "$(nice sh -c "$(cat r.txt)")"',
            "its content goes to a command: `nice` may do more with it than read it",
        ),
        ("jq --from-file=r.txt", "`jq` runs it"),
        ("sort --compress-program r.txt x", "`sort` runs it"),
        ("gh extension install r.txt", "`gh` may do more with it than read it"),
        ("jq -n -f r.txt", "`jq` runs it"),
        ("x=r.txt", "its name goes into a variable"),
        ("terraform apply r.txt", "`terraform` may do more with it than read it"),
        ("(chmod +x r.txt)", "`chmod` may do more with it than read it"),
        ("cat a # r.txt", "its name stands in a comment"),
    ],
)
def test_a_file_that_may_be_run(script: str, reason: str) -> None:
    assert _why(script) == reason


@pytest.mark.parametrize(
    "script",
    [
        "bash -c 'x'",
        "bash -s < r.txt",
        "bash",
        "python3 - < r.txt",
        "cat r.txt | (bash)",
        "if true; then eval x; fi",
        "x=$(source r.txt)",
        "true; exec r.txt",
        "cat r.txt > a.sh",
        "cat r.txt >> a.sh",
        "cat r.txt >/dev/null/../../a.sh",
        'cat r.txt > "$GITHUB_STEP_SUMMARY/../a.sh"',
        "echo x >/tmp/y",
        "$CMD r.txt",
        '"$CMD" r.txt',
        "echo $'a'",
        "echo 'a",
        'echo "a',
        "echo $(cat r.txt",
        "case x in a) cat r.txt;; esac",
        "sudo cat r.txt",
        "find . -exec cat r.txt ';'",
    ],
)
def test_what_it_does_not_know_is_unclear(script: str) -> None:
    assert unclear(script) is not None


def test_harmless_redirections_are_clear() -> None:
    assert unclear('cat r.txt 2>&1 >/dev/null; cat r.txt >> "$GITHUB_STEP_SUMMARY"') is None
    assert unclear('echo "a > b" # c > d') is None


def test_one_entry_for_each_character() -> None:
    script = 'a "$(b \'c d\' ${E:-f})" ${{ github.sha }} \\" # "g\n'
    assert len(spots(script)) == len(script)
    with pytest.raises(Unclear, match="brackets"):
        spots("a)")
