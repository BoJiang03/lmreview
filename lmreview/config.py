"""Configuration: the settings (config.toml, then the file $LMREVIEW_CONFIG), the paths (Config) and the
project under review ([project]: localize).

Paths: env vars, then [paths] in config.toml, then the defaults below.

Defaults: a checkout of this repo uses its data/ dir (eval data, clones); an installed copy uses
~/.cache/lmreview/ and clones LMCache (and vLLM, if a prompt needs it) there on first use.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import os
import pathlib
import re

# ---- settings ------------------------------------------------------------------------------------
# lmreview's settings: lmreview/config.toml, then the keys set in the file $LMREVIEW_CONFIG.

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.10: the vendored copy of the same parser
    from ._vendor import tomli as tomllib

DEFAULTS = pathlib.Path(__file__).resolve().parent / "config.toml"


def _merge(base: dict, over: dict, where: str = "") -> dict:
    """`over` on top of `base`; a key `base` does not have is an error."""
    out = copy.deepcopy(base)
    for k, v in over.items():
        if k not in base:
            raise KeyError(f"unknown setting {where}{k} in {os.environ.get('LMREVIEW_CONFIG')}")
        out[k] = _merge(base[k], v, f"{where}{k}.") if isinstance(base[k], dict) else v
    return out


@functools.lru_cache(maxsize=None)
def _load(user: str | None) -> dict:
    s = tomllib.loads(DEFAULTS.read_text())
    return _merge(s, tomllib.loads(pathlib.Path(user).read_text())) if user else s


def settings() -> dict:
    """All settings as nested dicts (see config.toml). Do not modify the result."""
    return _load(os.environ.get("LMREVIEW_CONFIG") or None)


def get(section: str, key: str) -> object:
    """One setting, e.g. get("review", "effort")."""
    return settings()[section][key]


_ROOT = pathlib.Path(__file__).resolve().parent.parent
_CACHE = pathlib.Path(os.environ.get("XDG_CACHE_HOME", pathlib.Path.home() / ".cache")) / "lmreview"


def _setting(env: str, key: str) -> str:
    """$env if set, else [paths] `key` of the settings ("" = not set), with {uid} filled in."""
    return (os.environ.get(env) or str(get("paths", key))).replace("{uid}", str(os.getuid()))


def _default(env: str, key: str, local: pathlib.Path, cached: pathlib.Path) -> pathlib.Path:
    """$env or the setting if set, else `local` if it exists (this checkout), else `cached`."""
    if v := _setting(env, key):
        return pathlib.Path(v)
    return local if local.exists() else cached


@dataclasses.dataclass(frozen=True)
class Config:
    """Paths used by the library.

    Attributes:
        repo: a full LMCache clone with an `origin` remote (snapshots and diffs come from here);
            cloned on first use if missing.
        sandbox: scratch dir for agent workspaces; must not contain anything the agent shouldn't see.
        data: dataset / runs / scores dir (eval only).
        vllm: a vLLM clone with an `origin` remote (for prompts that declare `context: vllm`);
            cloned on first use if missing.
    """

    repo: pathlib.Path = _default("LMREVIEW_REPO", "repo", _ROOT / "data" / "LMCache", _CACHE / "LMCache")
    # outside $HOME and /tmp: an agent with a shell is denied reading those (see llm.sandbox_settings)
    sandbox: pathlib.Path = pathlib.Path(_setting("LMREVIEW_SANDBOX", "sandbox") or f"/var/tmp/lmreview-{os.getuid()}/sandbox")
    data: pathlib.Path = _default("LMREVIEW_DATA", "data", _ROOT / "data", _CACHE / "data")
    vllm: pathlib.Path = _default("LMREVIEW_VLLM", "vllm", _ROOT / "data" / "vllm", _CACHE / "vllm")


# reviewer.md, rulecheck.md, rulepick.md: LMCache's in the package; another project's from its `watch` home
PROMPTS = pathlib.Path(_setting("LMREVIEW_PROMPTS", "prompts") or pathlib.Path(__file__).resolve().parent / "prompts")
RULES = pathlib.Path(__file__).resolve().parent / "rules"  # distilled rulebooks, versioned in git
REPO_URLS = {"repo": f"https://github.com/{os.environ.get('LMREVIEW_GH_REPO', 'LMCache/LMCache')}.git", "vllm": "https://github.com/vllm-project/vllm.git"}



# ---- project -------------------------------------------------------------------------------------
# The project under review: [project] in config.toml. The built-in prompts were written for LMCache;
# `localize` rewrites their mentions of it for another project, and leaves them byte for byte as they are
# for LMCache (so prompt ids, and every cached run and score, stay valid).

LMCACHE, LMCACHE_ABOUT = "LMCache", "a KV-cache layer for LLM inference engines such as vLLM"
NAME, ABOUT = str(get("project", "name")), str(get("project", "about"))


def _phrase(s: str) -> str:
    """A regex for `s` that allows any whitespace (a line break) between its words."""
    return r"\s+".join(map(re.escape, s.split()))


def localize(text: str, name: str | None = None, about: str | None = None) -> str:
    """`text` with LMCache's name and description replaced by the project's."""
    name, about = name or NAME, ABOUT if about is None else about
    if (name, about) == (LMCACHE, LMCACHE_ABOUT):
        return text
    text = re.sub(_phrase(f"LMCache ({LMCACHE_ABOUT})"), f"{name} ({about})" if about else name, text)
    text = re.sub(r"\s*" + _phrase(f"(LMCache is {LMCACHE_ABOUT})"), f" ({name} is {about})" if about else "", text)
    text = re.sub(r"\s*" + _phrase(f"({LMCACHE_ABOUT})"), f" ({about})" if about else "", text)  # "the LMCache team (a ...)"
    text = text.replace('"lmcache/..."', '"src/..."')
    return re.sub(r"\bLMCache\b", name, text)


def localize_module(ns: dict) -> None:
    """Localize every module-level prompt (an upper-case str constant) of a module, in place."""
    if (NAME, ABOUT) == (LMCACHE, LMCACHE_ABOUT):
        return
    for k, v in list(ns.items()):
        if k.isupper() and isinstance(v, str) and "LMCache" in v:
            ns[k] = localize(v)
