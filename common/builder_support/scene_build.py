# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Year: 2026
"""What one load makes, held back from the scene until it is complete.

Material slots, collection links and parents each make Blender rebuild its dependency graph at the next redraw (about
0.3 s with 300 buildings). A load that shows a frame between two buildings therefore creates its datablocks unattached,
notes the rest here and does it in one ``commit``. Until then the scene and its World are untouched."""

from __future__ import annotations

import gc
import os
import tempfile
import time
from contextlib import contextmanager
from typing import NamedTuple

import bpy

from ...shared import georef as gr
from ...shared import object_helpers
from ...shared.materials_common import plain_surface
from ..background_job import TEMP_PREFIX


def _plain(value):
    return value.to_dict() if hasattr(value, "to_dict") else value.to_list() if hasattr(value, "to_list") else value


def _alive(block) -> bool:
    """False once an undo or a purge removed ``block``."""
    try:
        return block.session_uid is not None
    except ReferenceError:
        return False


def _props(block) -> dict:
    return {k: _plain(block[k]) for k in block.keys()}


def in_job_folder(path: str) -> bool:
    prefix = os.path.join(tempfile.gettempdir(), TEMP_PREFIX)
    return os.path.normcase(os.path.realpath(path)).startswith(os.path.normcase(os.path.realpath(prefix)))


class MaterialIndex(dict):
    """``{name: material}`` as ``bpy.data.materials[name]`` answers (a local one before a linked one), without its walk
    through the whole list. ``made`` gets every material and image added through it, ``reused`` how the file's own
    materials looked before a load wrote into them."""

    def __init__(self, made=None):
        super().__init__((m.name, m) for m in reversed(bpy.data.materials[:]))
        self.made = [] if made is None else made
        self.reused, self._own = {}, set()

    def add(self, mat) -> None:
        self[mat.name] = mat
        self._own.add(mat)
        self.made.append(mat)

    def reuse(self, name: str):
        mat = self[name]
        if mat not in self._own and mat not in self.reused:
            # shortcut: not its node values (X3D roughness, emission); save them too once a file overwrites other ones
            self.reused[mat] = _props(mat)
        return mat

    def load_image(self, path: str):
        n = len(bpy.data.images)
        img = bpy.data.images.load(path, check_existing=True)
        if len(bpy.data.images) > n:
            self.made.append(img)
            if in_job_folder(path):   # deleted when the job ends
                img.pack()
        return img


class _Mark(NamedTuple):
    created: int
    links: int
    parents: int


class SceneBuild:
    """``with SceneBuild() as build:`` around a whole load: an error or a cancelled job (GeneratorExit) removes what it
    created, by this list and nothing else, and puts the World back."""

    def __init__(self):
        self.t0 = time.perf_counter()
        self.created = []       # objects, meshes, materials, images, collections
        self.slots = {}         # mesh -> its materials; polygons already point into this list
        self.links = []         # (collection, object or collection)
        self.parents = []       # (child, parent, parent inverse or None)
        self.world = None       # World keys to write; None: the World is not touched
        self.sub_collections = {}
        self.at_commit = []     # called at the end of ``commit``
        self._materials = self._undo_world = None

    # --- while building
    @property
    def materials(self) -> MaterialIndex:
        if self._materials is None:
            self._materials = MaterialIndex(self.created)
        return self._materials

    def add(self, block):
        self.created.append(block)
        return block

    def slots_of(self, mesh) -> list:
        if mesh not in self.slots:
            self.slots[mesh] = list(mesh.materials)
        return self.slots[mesh]

    def link(self, collection, block) -> None:
        self.links.append((collection, block))

    def parent(self, child, parent, inverse=None) -> None:
        self.parents.append((child, parent, inverse))

    def collection(self, name: str, parent=None):
        """A new collection, below ``parent`` when given."""
        coll = self.add(bpy.data.collections.new(name))
        if parent is not None:
            self.link(parent, coll)
        return coll

    def sub_collection(self, root, name: str):
        """The child ``name`` of ``root``, made when there is none."""
        if (root, name) not in self.sub_collections:
            self.sub_collections[root, name] = (next((c for c in root.children if c.name == name), None)
                                                or self.collection(name, root))
        return self.sub_collections[root, name]

    def has_objects(self) -> bool:
        return any(isinstance(b, bpy.types.Object) for b in self.created)

    # --- the end
    def commit(self) -> None:
        """Everything that makes Blender rebuild its dependency graph, at once."""
        for mesh, materials in self.slots.items():
            _set_slots(mesh, materials)
        for coll, block in self.links:
            (coll.objects if isinstance(block, bpy.types.Object) else coll.children).link(block)
        for child, parent, inverse in self.parents:
            child.parent = parent
            if inverse is not None:
                child.matrix_parent_inverse = inverse
        if self.world is not None:
            self._write_world()
        for call in self.at_commit:
            call()

    def _write_world(self) -> None:
        scene, before = bpy.context.scene, gr.world()
        self._undo_world = (scene, scene.world, before, _props(before) if before is not None else {})
        world = gr.georef_world(scene)
        for key, value in self.world.items():
            if isinstance(value, float):
                gr.set_world_float(world, key, value)
            else:
                world[key] = value

    def new_objects(self) -> list:
        """The objects of this load, in the order of ``bpy.data.objects``."""
        mine = {b for b in self.created if isinstance(b, bpy.types.Object)}
        return [o for o in bpy.data.objects if o in mine]

    @property
    def seconds(self) -> float:
        return time.perf_counter() - self.t0

    # --- undo what was made
    def mark(self) -> _Mark:
        return _Mark(len(self.created), len(self.links), len(self.parents))

    def roll_back(self, mark: _Mark = _Mark(0, 0, 0)) -> set:
        """Remove what was made since ``mark``; returns it (dead references, good only for lookups)."""
        gone = set(self.created[mark.created:])
        # rebuilt, not deleted from: a block an undo removed has another hash than the key it was stored under
        self.slots = {k: v for k, v in self.slots.items() if k not in gone}
        self.sub_collections = {k: v for k, v in self.sub_collections.items() if v not in gone}
        if self._materials is not None:
            for name in [n for n, m in self._materials.items() if m in gone]:
                del self._materials[name]
        bpy.data.batch_remove([b for b in self.created[mark.created:] if _alive(b)])
        del self.created[mark.created:], self.links[mark.links:], self.parents[mark.parents:]
        return gone

    def __enter__(self):
        # one full collection walks everything Blender's Python holds and stops the window for 0.15 s and more,
        # also when it starts in the thread that reads the file
        self._gc = gc.isenabled()
        gc.disable()
        return self

    def __exit__(self, kind, _exc, _tb):
        if self._gc:
            gc.enable()
        if kind is None:
            return
        self.roll_back()
        for mat, props in (self._materials.reused if self._materials is not None else {}).items():
            if _alive(mat):
                _restore(mat, props)
        if self._undo_world is not None:
            scene, scene_world, before, props = self._undo_world
            if _alive(scene) and (scene_world is None or _alive(scene_world)):
                scene.world = scene_world
            if before is not None:
                if _alive(before):
                    _restore(before, props)
            elif gr.world() is not None:
                bpy.data.worlds.remove(gr.world())


class HeldBuild(SceneBuild):
    """The same for repairs, which also move and remove objects. ``object_helpers.children_of``, ``parent_now`` and
    ``slots_now`` answer as if it were done already, and so does an export."""

    def __init__(self):
        super().__init__()
        self.parent_of, self.worlds, self.removed = {}, {}, {}   # {child: parent}, {child: matrix}, {object: None}
        self.plain = {}   # {new material: its colour}, for ``plain_surface``: setting a node's group is a rebuild too

    def parent(self, child, parent, inverse=None) -> None:
        super().parent(child, parent, inverse)
        self.parent_of[child] = parent

    def move(self, child, parent) -> None:
        """Below ``parent``, at the place where ``child`` is now."""
        self.worlds[child] = child.matrix_world.copy()
        self.parent(child, parent)

    def collections_of(self, obj) -> list:
        return [c for c, block in self.links if block == obj] or list(obj.users_collection)

    def copy(self, mat):
        """A copy of ``mat``; plain when ``mat`` is or will be."""
        new = mat.copy()
        if mat in self.plain:
            self.plain[new] = self.plain[mat]
        return new

    def users(self, mat) -> int:
        return mat.users + sum(now.count(mat) - mesh.materials[:].count(mat) for mesh, now in self.slots.items())

    @property
    def waiting(self) -> bool:
        return bool(self.links or self.parents or self.removed
                    or any(mesh.materials[:] != now for mesh, now in self.slots.items()))

    def commit(self) -> None:
        super().commit()
        for mat, rgba in self.plain.items():
            plain_surface(mat, rgba)
        for child, world in self.worlds.items():
            child.matrix_world = world
        if self.removed:
            meshes = {o.data: None for o in self.removed if o.data}
            mats = {m: None for me in meshes for m in me.materials if m}
            for blocks in (self.removed, meshes, mats):   # what nothing else uses goes with them
                bpy.data.batch_remove([b for b in blocks if blocks is self.removed or not b.users])


@contextmanager
def held_build():
    """Inside this block repairs attach, move and remove nothing; the outermost one does it all at its end, also after an
    error or a cancelled job: what was repaired until then stays."""
    if object_helpers.held is not None:
        yield object_helpers.held
        return
    with object_helpers.scene_maps():
        build = object_helpers.held = HeldBuild()
        try:
            yield build
        finally:
            object_helpers.held = None
            build.commit()
            object_helpers.hierarchy_changed()


def _restore(block, props: dict) -> None:
    now = _props(block)
    for key in now.keys() - props.keys():
        del block[key]
    for key, value in props.items():
        if key not in now or now[key] != value:
            block[key] = value


def _set_slots(mesh, materials: list) -> None:
    have = len(mesh.materials)
    if have and list(mesh.materials) != materials[:have]:
        index = [0] * len(mesh.polygons)   # clear() sets every polygon to slot 0
        mesh.polygons.foreach_get("material_index", index)
        mesh.materials.clear()
        have = 0
    else:
        index = None
    for mat in materials[have:]:
        mesh.materials.append(mat)
    if index is not None:
        mesh.polygons.foreach_set("material_index", index)
