# AEyes Project Database v1 — Packaging Smoke Test

**Branch:** `feature/project-database-foundation`  
**Status:** isolated packaging experiment; repository integration remains pending.

A scratch setuptools project matching the repository's `src` package layout was built with the intended package-data declaration:

```toml
[tool.setuptools.package-data]
"aeyes.project" = ["schema.sql"]
```

The generated wheel contained `aeyes/project/schema.sql`. The wheel was installed into an isolated target directory, and `importlib.resources.files("aeyes.project").joinpath("schema.sql").read_text()` successfully loaded the SQL from the installed package.

This confirms the package-resource approach works when the package-data declaration is present. The actual repository `pyproject.toml` still needs that declaration when the project package is integrated.

The scratch runtime used Python 3.13.5. The project's supported baseline is Python 3.12+, and the user's Windows environment is Python 3.12.2, so the final repository test run should explicitly validate on Python 3.12 as well.

This packaging check does not change repository code and does not replace a wheel build from the actual project.
