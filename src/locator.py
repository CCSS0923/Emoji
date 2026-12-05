"""Auto-discover Eternal Return client installation and Emotion Addressables bundles."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

import UnityPy


@dataclass
class ClientInfo:
    game_dir: str
    streaming_assets_dir: str
    addressables_dir: str
    version: str
    build_num: str
    rev: str
    catalog_hash: str


@dataclass
class BundlePlan:
    emotion_prefab_bundle: str
    emotion_atlas_bundle: str
    dependency_bundles: list[str]
    all_bundles: list[str]


def _read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _steam_library_paths() -> list[Path]:
    """Find Steam root and all Steam library directories from Windows registry & VDF."""
    steam_roots: list[Path] = []
    try:
        import winreg  # type: ignore

        for hive, subkey, val in [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        ]:
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    p, _ = winreg.QueryValueEx(k, val)
                    if p:
                        steam_roots.append(Path(p))
            except OSError:
                pass
    except ImportError:
        pass

    libraries: list[Path] = []
    seen: set[str] = set()

    def add_lib(p: Path) -> None:
        key = str(p).lower()
        if key not in seen and p.exists():
            seen.add(key)
            libraries.append(p)

    for root in steam_roots:
        add_lib(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            text = _read_text_safe(vdf)
            for m in re.finditer(r'"path"\s+"([^"]+)"', text):
                raw_path = m.group(1).replace("\\\\", "\\")
                add_lib(Path(raw_path))

    for drive in ["C", "D", "E", "F", "G"]:
        for sub in [
            f"{drive}:\\Program Files (x86)\\Steam",
            f"{drive}:\\Program Files\\Steam",
            f"{drive}:\\Steam",
            f"{drive}:\\SteamLibrary",
        ]:
            add_lib(Path(sub))

    return libraries


def find_game_dir(explicit_dir: Optional[str] = None) -> Path:
    """Locate Eternal Return installation directory."""
    if explicit_dir:
        p = Path(explicit_dir)
        if (p / "EternalReturn_Data" / "StreamingAssets").exists():
            return p
        raise FileNotFoundError(
            f"Specified game_dir does not contain EternalReturn_Data/StreamingAssets: {explicit_dir}"
        )

    for lib in _steam_library_paths():
        cand = lib / "steamapps" / "common" / "Eternal Return"
        if (cand / "EternalReturn_Data" / "StreamingAssets").exists():
            return cand

    raise FileNotFoundError(
        "Eternal Return installation not found automatically. "
        "Please set 'game_dir' in config.json or pass --game-dir."
    )


def inspect_client(explicit_dir: Optional[str] = None) -> ClientInfo:
    """Read version and Addressables metadata from the installed client."""
    game_dir = find_game_dir(explicit_dir)
    sa_dir = game_dir / "EternalReturn_Data" / "StreamingAssets"
    aa_dir = sa_dir / "aa" / "Addressables"
    if not aa_dir.exists():
        # Legacy Addressables fallback (StandaloneWindows64)
        alt = sa_dir / "aa" / "StandaloneWindows64"
        if alt.exists():
            aa_dir = alt
        else:
            raise FileNotFoundError(f"Addressables bundle directory not found under {sa_dir / 'aa'}")

    return ClientInfo(
        game_dir=str(game_dir),
        streaming_assets_dir=str(sa_dir),
        addressables_dir=str(aa_dir),
        version=_read_text_safe(sa_dir / "version") or "unknown",
        build_num=_read_text_safe(sa_dir / "buildNum") or "unknown",
        rev=_read_text_safe(sa_dir / "rev") or "unknown",
        catalog_hash=_read_text_safe(sa_dir / "aa" / "catalog.hash") or "unknown",
    )


def _extract_cab_name(external_path: str) -> Optional[str]:
    m = re.search(r"(CAB-[0-9a-fA-F]+)", external_path)
    return m.group(1) if m else None


def discover_emotion_bundles(
    client: ClientInfo,
    cache_path: Optional[Path] = None,
    force_rescan: bool = False,
) -> BundlePlan:
    """Discover the Emotion prefab bundle, Emotion atlas bundle, and all CAB dependencies.

    Zero hardcoded bundle hashes: scans Addressables bundles and caches the mapping
    keyed by (version, build_num, rev, catalog_hash).
    """
    cache_key = {
        "addressables_dir": client.addressables_dir,
        "version": client.version,
        "build_num": client.build_num,
        "rev": client.rev,
        "catalog_hash": client.catalog_hash,
    }

    if cache_path and cache_path.exists() and not force_rescan:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("key") == cache_key:
                plan_data = cached["plan"]
                if all(Path(p).exists() for p in plan_data["all_bundles"]):
                    return BundlePlan(**plan_data)
        except Exception:
            pass

    aa_dir = Path(client.addressables_dir)
    bundle_files = sorted(aa_dir.glob("*.bundle"))
    if not bundle_files:
        raise FileNotFoundError(f"No .bundle files found in {aa_dir}")

    print(f"[locator] Scanning {len(bundle_files)} Addressables bundles for Emotion assets...")

    emotion_prefab_bundle: Optional[str] = None
    emotion_atlas_bundle: Optional[str] = None
    cab_to_bundle: dict[str, str] = {}
    needed_cabs: set[str] = set()

    for idx, bpath in enumerate(bundle_files, 1):
        try:
            env = UnityPy.load(str(bpath))
        except Exception:
            continue

        # Record CAB names contained in this bundle
        for af in env.files.values():
            if hasattr(af, "files"):
                for cname in af.files.keys():
                    if cname.startswith("CAB-"):
                        cab_to_bundle[cname] = str(bpath)

        # Check containers
        containers = env.container
        if not emotion_prefab_bundle:
            if any("prefab/emotion/" in k.lower() for k in containers.keys()):
                emotion_prefab_bundle = str(bpath)
                for af in env.files.values():
                    if hasattr(af, "files"):
                        for inner in af.files.values():
                            if hasattr(inner, "externals"):
                                for ext in inner.externals:
                                    cab = _extract_cab_name(ext.path)
                                    if cab:
                                        needed_cabs.add(cab)
                print(
                    f"  -> Found Emotion prefab bundle: {bpath.name} "
                    f"({len(containers)} assets, {len(needed_cabs)} external CABs)"
                )

        if not emotion_atlas_bundle:
            if any(
                "emotion.spriteatlas" in k.lower() for k in containers.keys()
            ):
                emotion_atlas_bundle = str(bpath)
                print(f"  -> Found Emotion SpriteAtlas bundle: {bpath.name}")

        # Early exit once we found both primary bundles and all needed CABs
        if (
            emotion_prefab_bundle
            and emotion_atlas_bundle
            and needed_cabs
            and needed_cabs.issubset(cab_to_bundle.keys())
        ):
            print(f"  -> All dependencies resolved after checking {idx}/{len(bundle_files)} bundles.")
            break

    if not emotion_prefab_bundle:
        raise RuntimeError("Could not find Prefab/Emotion bundle in Addressables.")

    dep_bundles: list[str] = []
    seen_deps: set[str] = {emotion_prefab_bundle}

    if emotion_atlas_bundle and emotion_atlas_bundle not in seen_deps:
        dep_bundles.append(emotion_atlas_bundle)
        seen_deps.add(emotion_atlas_bundle)

    for cab in sorted(needed_cabs):
        bp = cab_to_bundle.get(cab)
        if bp and bp not in seen_deps:
            dep_bundles.append(bp)
            seen_deps.add(bp)
        elif not bp:
            print(f"  [warn] External CAB not found in Addressables: {cab}")

    all_bundles = [emotion_prefab_bundle] + dep_bundles
    plan = BundlePlan(
        emotion_prefab_bundle=emotion_prefab_bundle,
        emotion_atlas_bundle=emotion_atlas_bundle or "",
        dependency_bundles=dep_bundles,
        all_bundles=all_bundles,
    )

    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"key": cache_key, "plan": asdict(plan)}, indent=2),
            encoding="utf-8",
        )

    return plan
