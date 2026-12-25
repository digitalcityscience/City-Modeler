# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
from __future__ import annotations
from typing import Tuple
import os, re, shutil
import bpy

__all__ = ["_rel_image_uri", "_ensure_export_texture", "missing_textures", "textured_features"]


def missing_textures(scene) -> dict:
    """``{gml:id: object name}`` of the top-level features with a texture whose image is neither packed nor on disk:
    a writer can only leave that texture out."""
    return _with_images(scene, {img for img in bpy.data.images if img.source == 'FILE' and not img.packed_file
                                and not os.path.isfile(bpy.path.abspath(img.filepath, library=img.library))})


def textured_features(scene) -> dict:
    """``{gml:id: object name}`` of the top-level features with a texture."""
    return _with_images(scene, {img for img in bpy.data.images if img.source == 'FILE'})


def _with_images(scene, images) -> dict:
    if not images:
        return {}
    from .export_scope import scope_ids, top_level_feature_objects
    mats = {m for m in bpy.data.materials if m.node_tree
            and any(n.type == 'TEX_IMAGE' and n.image in images for n in m.node_tree.nodes)}
    ids = scope_ids(o for o in scene.objects if o.type == 'MESH' and mats.intersection(o.data.materials))
    roots = top_level_feature_objects(scene)
    return {i: roots[i].name for i in ids if i in roots}


def no_image_text(names) -> str:
    names = sorted(names)
    return (f"{len(names)} building{'s lose' if len(names) != 1 else ' loses'} a texture, its image file is missing: "
            + ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")) if names else ""

def _rel_image_uri(p: str) -> str:
    """
    Gibt eine URI wie 'appearance/<Dateiname>' zurück.
    Erzwingt Vorwärtsschrägstriche, ignoriert Verzeichnispfade.
    """
    if not p:
        return "appearance/"
    fname = os.path.basename(str(p).rstrip("/\\"))
    return f"appearance/{fname}".replace("\\", "/")

def _ensure_export_texture(src_path: str, out_dir: str, used_names: set) -> Tuple[str, str]:
    """
    Kopiert src_path nach <out_dir>/appearance/<basename> und gibt
    (abs_dest, rel_uri) zurück. Erzeugt eindeutige Dateinamen.
    """
    if not src_path:
        return "", ""

    # Immer appearance-Ordner verwenden
    folder = "appearance"
    apdir = os.path.join(out_dir, folder)
    os.makedirs(apdir, exist_ok=True)

    base = os.path.basename(src_path).replace("\\", "/")
    base = base.split("/")[-1]
    name, ext = os.path.splitext(base)
    if not ext:
        ext = ".jpg"  # Fallback
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name) + ext

    cand = safe
    i = 2
    while cand.lower() in used_names:
        cand = f"{safe[:-len(ext)]}_{i}{ext}"
        i += 1
    used_names.add(cand.lower())

    abs_dest = os.path.join(apdir, cand)
    try:
        if os.path.isfile(src_path):
            shutil.copy2(src_path, abs_dest)
        else:
            # packed / nicht gespeicherte Bilder
            for img in bpy.data.images:
                fp = bpy.path.abspath(getattr(img, "filepath", "") or "")
                if fp and os.path.normcase(fp) == os.path.normcase(src_path):
                    if img.packed_file:   # its very bytes, not encoded again
                        with open(abs_dest, "wb") as fh:
                            fh.write(img.packed_file.data)
                    else:
                        img.save(filepath=abs_dest, save_copy=True)   # the image keeps its own path
                    break
    except Exception:
        pass

    rel_uri = f"{folder}/{cand}".replace("\\", "/")
    return abs_dest, rel_uri


