# Third-party dependencies and distribution boundary

The application source and application wheel do not bundle third-party dependency wheels, a Python runtime, FFmpeg, fonts, images, or copied DSP/UI source. Setup downloads dependencies under their own licenses. Task-local downloaded wheels and environments are qualification inputs, not application distribution contents. Preserve the original 0.1.0 wheel and its historical evidence separately.

## Recorded Windows dependency inventory — 2026-10-29

The table records a specific qualification run. Recheck artifact hashes and license metadata against this checkout before distribution. The recorded locks selected ordinary GIL-enabled CPython 3.13 AMD64 Windows artifacts: 19 runtime packages in [requirements.lock](requirements.lock), plus 11 developer/build packages in [requirements-dev.txt](requirements-dev.txt). Their hashes were calculated from the downloaded wheels, then used for installation with `--require-hashes`. Exact filenames, hashes, and download provenance are recorded in the Windows artifact inventory (external qualification archive).

`pip-licenses` 5.5.5 inspected the actual Windows development environment, including its bootstrap pip: all 31 installed distributions had an identified license and retained license text. The table records reported metadata; generic BSD labels are not a claim that every embedded component has the same license. Full license/notice text and native-wheel hashes are retained with the separate Windows qualification archive, which is excluded from this checkout.

| Distribution | Version | Role | Observed license metadata |
|---|---|---|---|
| annotated-doc | 0.0.4 | Runtime | MIT |
| annotated-types | 0.8.0 | Runtime | MIT |
| anyio | 4.14.2 | Runtime | MIT |
| cffi | 2.0.0 | Runtime | MIT |
| click | 8.1.8 | Runtime | BSD License |
| colorama | 0.4.6 | Runtime, Windows | BSD License |
| fastapi | 0.135.0 | Runtime | MIT |
| h11 | 0.16.0 | Runtime | MIT |
| idna | 3.17 | Runtime | BSD-3-Clause |
| numpy | 2.3.5 | Runtime | BSD License; bundled notices below |
| pycparser | 3.0 | Runtime | BSD-3-Clause |
| pydantic | 2.13.5 | Runtime | MIT |
| pydantic-core | 2.46.5 | Runtime | MIT |
| scipy | 1.17.0 | Runtime | BSD License; bundled notices below |
| soundfile | 0.13.1 | Runtime | BSD License; bundled libsndfile below |
| starlette | 1.3.1 | Runtime | BSD-3-Clause |
| typing-extensions | 4.16.0 | Runtime | PSF-2.0 |
| typing-inspection | 0.4.4 | Runtime | MIT |
| uvicorn | 0.48.0 | Runtime | BSD-3-Clause |
| certifi | 2026.10.19 | Developer/test | MPL-2.0 |
| coverage | 7.13.3 | Developer/test | Apache-2.0 |
| httpcore | 1.0.9 | Developer/test | BSD-3-Clause |
| httpx | 0.28.1 | Developer/test | BSD License |
| iniconfig | 2.3.0 | Developer/test | MIT |
| packaging | 25.0 | Developer/test | Apache Software License; BSD License |
| pluggy | 1.6.0 | Developer/test | MIT |
| pygments | 2.20.0 | Developer/test | BSD-2-Clause |
| pytest | 9.0.3 | Developer/test | MIT |
| pytest-cov | 7.0.0 | Developer/test | MIT |
| setuptools | 84.2.1 | Build backend | MIT |
| pip | 26.2.2 | Environment bootstrap, outside application locks | MIT |

The selected NumPy and SciPy Windows wheels contain dynamically linked OpenBLAS, with BSD-3-Clause OpenBLAS and BSD-3-Clause-Open-MPI LAPACK notices. Their notices also identify statically linked GCC runtime code as **GPL-3.0-or-later WITH GCC-exception-3.1**; preserve the exception and complete terms. NumPy contains additional component notices and an MSVC runtime DLL. The actual `soundfile-0.13.1-py2.py3-none-win_amd64.whl` includes `_soundfile_data/libsndfile_x64.dll` and an **LGPL-2.1** `COPYING` file, separate from SoundFile's BSD wrapper license. The evidence retains every license/notice member found in these three wheels, rather than relying only on package classifiers.

Any future redistribution of dependency binaries requires review of their complete notices, applicable source/relinking conditions, exceptions, and native component provenance. This inventory does not grant legal clearance or establish complete licensing coverage for every embedded binary. The application wheel does not redistribute these dependency DLLs.

`pip-audit` 2.10.1 queried the PyPI vulnerability service with `--strict --require-hashes`: all 19 runtime and all 30 combined runtime/developer/build pins were covered, with no reported known vulnerabilities, skipped packages, ignored advisories, or automatic fixes. The complete developer audit explicitly supplied both lock files through the supported `--disable-pip` collection route; separate hash-verified installation and dependency consistency checks remain required. Earlier incomplete collection attempts are retained in the qualification evidence: the normal resolver omitted already-satisfied setuptools, and single-file parsing did not expand the nested runtime file. A zero process exit was not treated as complete coverage.

These results are package-advisory and license-inventory observations at the recorded time. They are not a native-DLL vulnerability audit, a vulnerability-free guarantee, Windows/Edge application acceptance, or owner listening approval. The audit tools were installed separately from application environments; their exact versions, acquisition report, and dependency inventory are retained with the qualification evidence.

## Historical 0.1.0 build evidence

The following original delivery statements and version table are retained as historical build-environment evidence. References to "this ZIP", absent Windows testing, and version-only pins describe that delivery, not the current Windows locks or checks above.

No third-party dependency wheels, Python runtime, FFmpeg binary, fonts, images, or copied DSP/UI source are bundled. The included application wheel contains this application only. Initial setup downloads dependencies under their own licenses. The following metadata was read from the installed build-environment distributions; review actual Windows wheel contents and licenses before redistribution.

| Distribution | Version | Declared license / metadata |
|---|---|---|
| numpy | 2.3.5 | Copyright (c) 2005-2025, NumPy Developers. |
| scipy | 1.17.0 | Copyright (c) 2001-2002 Enthought, Inc. 2003, SciPy Developers. |
| soundfile | 0.13.1 | BSD 3-Clause License |
| cffi | 2.0.0 | MIT |
| pycparser | 3.0 | BSD-3-Clause |
| fastapi | 0.128.2 | MIT |
| starlette | 0.50.0 | BSD-3-Clause |
| anyio | 4.13.0 | MIT |
| idna | 3.17 | BSD-3-Clause |
| annotated-doc | 0.0.4 | MIT |
| pydantic | 2.13.5 | MIT |
| pydantic-core | 2.46.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
| uvicorn | 0.48.0 | BSD-3-Clause |
| click | 8.1.8 | See installed metadata/license files |
| h11 | 0.16.0 | MIT |
| colorama (Windows only; not installed/tested here) | 0.4.6 | BSD-3-Clause; verify downloaded wheel |

Test tooling is development-only: pytest, pytest-cov/coverage, httpx and transitive dependencies; Playwright/Chromium were used for offline UI evidence but are not required or shipped. Node is optional syntax tooling.

No `libsndfile` binary is redistributed in this ZIP; the installed SoundFile wheel may include libsndfile. The exact decoder version is recorded in every result.

In the historical 0.1.0 build, runtime packages were pinned only by version. No dependency vulnerability audit or clean Windows resolver installation was completed because outbound build downloads were unavailable. No claim of license clearance for a future bundled executable is made.
