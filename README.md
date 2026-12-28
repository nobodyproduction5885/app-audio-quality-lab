# Audio Quality Lab

**Test project · Evaluation lab** · Source under review

Compare local audio analysis with listening notes in an experimental test workspace.

[Current scope](docs/STATUS.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Notices](THIRD-PARTY-NOTICES.md)

## Try a small example

Start with [`tests/test_analysis.py`](tests/test_analysis.py).

Begin with a controlled signal. Record the amplitude, sample rate and analysis settings before comparing listener notes. See [Windows setup](START-HERE.md).

## Scope and data

The recorded dependency inventory covers a specific Windows Python environment. Audio playback, listening results and installation on other systems need separate checks.

Use fictional inputs in a separate workspace. Keep credentials, personal data, exports and backups outside the checkout.

## Check the source

Use a dedicated Python environment that meets the [project requirements](pyproject.toml). Install the Python `build` frontend in that environment before building a wheel. Start in a clean checkout at the repository root.

```sh
python -m build --wheel
```

The [dependency notice](THIRD-PARTY-NOTICES.md) records the scope of earlier checks. Use the current lockfiles to evaluate this checkout.

These checks cover selected components. See [validation boundaries](docs/STATUS.md) before using the results to assess a release.

## License

[Source-available evaluation](LICENSE) applies to the original project material. Third-party components retain their own terms.
