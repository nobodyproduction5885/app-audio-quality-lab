# Audio Quality Lab · Current scope

Compare local audio analysis with listening notes in an experimental test workspace.

The recorded dependency inventory covers a specific Windows Python environment. Audio playback, listening results and installation on other systems need separate checks.

## Validation boundaries

Start with the [source instructions](../README.md) and the [example or implementation](../tests/test_analysis.py). Compare the observed result with the expected behavior before relying on it.

The [dependency notice](../THIRD-PARTY-NOTICES.md) records the scope of earlier checks. Use the current lockfiles to evaluate this checkout.

Run `python scripts/check-public-source.py` with Python 3.10 or later for an offline link and inventory check. It does not install dependencies, start a service or validate application behavior.

## Test references

- [`tests/test_analysis.py`](../tests/test_analysis.py)
- [`tests/test_bounded_intake.py`](../tests/test_bounded_intake.py)
- [`tests/test_cli.py`](../tests/test_cli.py)

## Reporting results

Record the commit, operating system, tool versions, exact command and observed output. Distinguish source checks from interactive use, installation and release qualification. Mark checks that require unavailable inputs as unverified.
