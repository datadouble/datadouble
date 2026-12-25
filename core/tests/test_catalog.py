# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import json
from pathlib import Path

import pytest

from datadouble.catalog import (
    CatalogError,
    CatalogLock,
    Change,
    ChangeKind,
    Column,
    ColumnKind,
    Dependency,
    LockChange,
    ObjectKind,
    ObjectRef,
    Requirement,
    RequirementKind,
    SourceObject,
    Table,
    VersionFrom,
    changes,
    definition_fingerprint,
    describe_changes,
    generated_from,
    normalize,
    read_lock,
    write_lock,
)
from datadouble.engine import EngineError, choose_databases, unmet
from datadouble.names import ColumnName, ColumnRef, EngineName, TableName, check_name
from fakes import catalog, table


def test_table_and_column_lookup() -> None:
    users = table("users", ["id", "email"])
    shop_catalog = catalog(users)
    assert shop_catalog.table(TableName.of("public", "users")) == users
    assert shop_catalog.table(TableName.of("public", "nope")) is None
    assert users.column(ColumnName("email")) is not None
    assert users.column(ColumnName("nope")) is None
    assert shop_catalog.names() == (users.name,)
    assert shop_catalog.without(frozenset({users.name})).tables == ()


def test_fingerprint_ignores_table_and_reference_order() -> None:
    users = table("users", ["id"])
    posts = table(
        "posts",
        ["id", "a", "b"],
        references=[("z_fk", ("a",), "users", ("id",)), ("a_fk", ("b",), "users", ("id",))],
    )
    reordered = posts.model_copy(update={"foreign_keys": tuple(reversed(posts.foreign_keys))})
    assert catalog(users, posts).fingerprint() == catalog(reordered, users).fingerprint()
    assert normalize(catalog(posts, users)).names() == (posts.name, users.name)


def test_column_order_is_part_of_the_fingerprint() -> None:
    assert (
        catalog(table("t", ["id", "a"])).fingerprint()
        != catalog(table("t", ["a", "id"])).fingerprint()
    )


def test_lock_round_trip(tmp_path: Path) -> None:
    lock = CatalogLock.of(catalog(table("users", ["id"]), table("a", ["id"])))
    path = tmp_path / "catalog.lock"
    write_lock(lock, path)
    assert path.read_text(encoding="utf-8").endswith("}\n")
    assert read_lock(path) == lock


def test_missing_lock(tmp_path: Path) -> None:
    with pytest.raises(CatalogError, match="datadouble lock"):
        read_lock(tmp_path / "catalog.lock")


def test_invalid_lock(tmp_path: Path) -> None:
    path = tmp_path / "catalog.lock"
    path.write_text('{"format": 2}', encoding="utf-8")
    with pytest.raises(CatalogError, match="not a valid catalog lock"):
        read_lock(path)


def test_hand_edited_lock(tmp_path: Path) -> None:
    path = tmp_path / "catalog.lock"
    write_lock(CatalogLock.of(catalog(table("users", ["id"]))), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["catalog"]["tables"][0]["name"]["name"] = "people"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CatalogError, match="edited by hand"):
        read_lock(path)


def test_names() -> None:
    assert str(TableName.of("public", "users")) == "public.users"
    assert str(TableName.of("users")) == "users"
    three = TableName.of("shop", "public", "users")
    assert (three.namespace, three.name, three.parts) == (
        ("shop", "public"),
        "users",
        ("shop", "public", "users"),
    )
    assert (three.outermost, TableName.of("users").outermost) == ("shop", "users")
    for bad in ((), ("", "users"), ("public", "")):
        with pytest.raises(ValueError, match="table name"):
            TableName.of(*bad)
    ref = ColumnRef(table=TableName.of("public", "users"), column=ColumnName("email"))
    assert str(ref) == "public.users.email"
    assert check_name("spec name", "pagila-1") == "pagila-1"
    with pytest.raises(ValueError, match="lowercase"):
        check_name("spec name", "Pagila")


def test_choosing_databases() -> None:
    present = ("shop", "billing_eu", "billing_us", "admin")
    reserved = frozenset({"admin"})
    assert choose_databases(present, ("*",), reserved) == ("billing_eu", "billing_us", "shop")
    assert choose_databases(present, ("shop", "billing_*", "shop")) == (
        "billing_eu",
        "billing_us",
        "shop",
    )
    for wanted, problem in (
        (("admin",), "admin belongs to the server itself"),
        (("nowhere",), "nowhere is not on the source"),
        (("archive_*",), "archive_\\* matches no database"),
    ):
        with pytest.raises(EngineError, match=problem):
            choose_databases(present, wanted, reserved)


def test_a_lock_it_cannot_write(tmp_path: Path) -> None:
    (tmp_path / "taken").write_text("not a directory", encoding="utf-8")
    with pytest.raises(CatalogError, match=r"cannot write the catalog lock .*taken/catalog.lock"):
        write_lock(
            CatalogLock.of(catalog(table("public.items", "id"))),
            tmp_path / "taken" / "catalog.lock",
        )


VECTOR = Requirement(kind=RequirementKind.EXTENSION, name="vector", version="0.8.2")
CUBE = Requirement(kind=RequirementKind.EXTENSION, name="cube", version="1.5")


def test_requirements_change_the_fingerprint_but_not_their_order() -> None:
    plain = catalog(table("users", ["id"]))
    with_two = plain.model_copy(update={"requirements": (VECTOR, CUBE)})
    reordered = plain.model_copy(update={"requirements": (CUBE, VECTOR)})
    assert with_two.fingerprint() != plain.fingerprint()
    assert with_two.fingerprint() == reordered.fingerprint()
    assert with_two.requirement("cube") == CUBE
    assert with_two.requirement("nope") is None
    assert str(VECTOR) == "extension vector 0.8.2"
    assert str(Requirement(kind=RequirementKind.MODULE, name="ReJSON")) == "module ReJSON"


def test_a_lock_without_requirements_is_written_as_before(tmp_path: Path) -> None:
    path = tmp_path / "catalog.lock"
    write_lock(CatalogLock.of(catalog(table("users", ["id"]))), path)
    assert "requirements" not in json.loads(path.read_text(encoding="utf-8"))["catalog"]
    lock = CatalogLock.of(
        catalog(table("users", ["id"])).model_copy(update={"requirements": (VECTOR,)})
    )
    write_lock(lock, path)
    assert read_lock(path) == lock


def test_a_requirement_says_where_its_version_came_from(tmp_path: Path) -> None:
    unknown = Requirement(
        kind=RequirementKind.PACKAGE, name="acme", version_from=VersionFrom.UNKNOWN
    )
    given = Requirement(
        kind=RequirementKind.PACKAGE, name="acme", version="1.4.0", version_from=VersionFrom.SPEC
    )
    assert str(unknown) == "package acme (version unknown)"
    assert str(given) == "package acme 1.4.0 (from the spec)"
    path = tmp_path / "catalog.lock"
    # A requirement whose version came from the source is written, and hashed, as before.
    plain = CatalogLock.of(
        catalog(table("users", ["id"])).model_copy(update={"requirements": (VECTOR,)})
    )
    write_lock(plain, path)
    assert "version_from" not in path.read_text(encoding="utf-8")
    assert (
        plain.fingerprint
        == plain.catalog.model_copy(update={"requirements": (VECTOR,)}).fingerprint()
    )
    lock = CatalogLock.of(
        catalog(table("users", ["id"])).model_copy(update={"requirements": (VECTOR, unknown)})
    )
    write_lock(lock, path)
    written = json.loads(path.read_text(encoding="utf-8"))["catalog"]["requirements"]
    assert {r["name"]: r.get("version_from") for r in written} == {
        "acme": "unknown",
        "vector": None,
    }
    assert read_lock(path) == lock
    assert (
        lock.fingerprint
        != CatalogLock.of(
            lock.catalog.model_copy(update={"requirements": (VECTOR, given)})
        ).fingerprint
    )
    before = lock.catalog
    after = before.model_copy(update={"requirements": (VECTOR, given)})
    assert [str(c) for c in changes(before, after)] == [
        "changed requirement package acme: 1.4.0 from the spec, was version unknown"
    ]
    added = changes(catalog(table("users", ["id"])), before)
    assert "added requirement package acme: version unknown" in [str(c) for c in added]


AUDIT = ObjectRef(kind=ObjectKind.FUNCTION, namespace=("public",), name="audit", signature="()")
USERS = TableName.of("public", "users")


def test_objects_change_the_fingerprint_but_not_their_order() -> None:
    plain = catalog(table("users", ["id"]))
    trigger = SourceObject(
        ref=ObjectRef(kind=ObjectKind.TRIGGER, namespace=("public",), name="users_audit"),
        fingerprint=definition_fingerprint("CREATE TRIGGER users_audit ..."),
        depends_on=(Dependency(object=AUDIT, inferred=True), Dependency(table=USERS)),
    )
    function = SourceObject(ref=AUDIT, fingerprint=definition_fingerprint("BEGIN  END"))
    with_two = plain.model_copy(update={"objects": (trigger, function)})
    reordered = plain.model_copy(
        update={
            "objects": (
                function,
                trigger.model_copy(update={"depends_on": tuple(reversed(trigger.depends_on))}),
            )
        }
    )
    assert with_two.fingerprint() != plain.fingerprint()
    assert with_two.fingerprint() == reordered.fingerprint()
    assert with_two.object(AUDIT) == function
    assert plain.object(AUDIT) is None
    assert definition_fingerprint("BEGIN  END  \r\n") == function.fingerprint
    assert definition_fingerprint("BEGIN END") != function.fingerprint
    assert str(AUDIT) == "function public.audit()"
    assert str(ObjectRef(kind=ObjectKind.TYPE, namespace=(), name="mood")) == "type mood"
    assert [str(edge) for edge in normalize(with_two).objects[1].depends_on] == [
        "function public.audit() (inferred)",
        "table public.users",
    ]
    assert trigger.needs_table(frozenset({USERS}))
    # Exact and inferred edges to one target sort the same whichever comes first.
    tie = (Dependency(table=USERS), Dependency(table=USERS, inferred=True))
    tied = [
        normalize(
            plain.model_copy(
                update={"objects": (function.model_copy(update={"depends_on": edges}),)}
            )
        )
        for edges in (tie, tuple(reversed(tie)))
    ]
    assert tied[0] == tied[1]
    assert [edge.inferred for edge in tied[0].objects[0].depends_on] == [False, True]
    with pytest.raises(ValueError, match="either a table or an object"):
        Dependency()


def test_a_lock_without_objects_is_written_as_before(tmp_path: Path) -> None:
    path = tmp_path / "catalog.lock"
    write_lock(CatalogLock.of(catalog(table("users", ["id"]))), path)
    assert "objects" not in json.loads(path.read_text(encoding="utf-8"))["catalog"]
    function = SourceObject(ref=AUDIT, fingerprint=definition_fingerprint("x"))
    lock = CatalogLock.of(
        catalog(table("users", ["id"])).model_copy(update={"objects": (function,)})
    )
    write_lock(lock, path)
    assert read_lock(path) == lock


def test_what_tables_need_is_written_only_when_they_need_something(tmp_path: Path) -> None:
    path = tmp_path / "catalog.lock"
    bare = catalog(table("users", ["id"]), table("orders", ["id"]))
    write_lock(CatalogLock.of(bare), path)
    written = json.loads(path.read_text(encoding="utf-8"))["catalog"]["tables"]
    assert all("depends_on" not in entry for entry in written)
    sequence = ObjectRef(kind=ObjectKind.SEQUENCE, namespace=("public",), name="users_id_seq")
    needing = bare.model_copy(
        update={
            "tables": (
                bare.tables[0].model_copy(
                    update={"depends_on": (Dependency(object=sequence),) * 2}
                ),
                bare.tables[1],
            )
        }
    )
    assert needing.fingerprint() != bare.fingerprint()
    lock = CatalogLock.of(needing)
    assert lock.catalog.tables[1].depends_on == (Dependency(object=sequence),)
    write_lock(lock, path)
    assert read_lock(path) == lock
    assert Dependency(object=sequence).target == sequence
    # A policy can read another table; that is a need too, not a foreign key.
    reader = Table(
        name=TableName.of("public", "users"),
        columns=(),
        depends_on=(Dependency(table=TableName.of("public", "orders")),),
    )
    assert reader.depends_on[0].target == TableName.of("public", "orders")


def test_unmet_requirements() -> None:
    available = (
        VECTOR.model_copy(update={"version": "0.8.7"}),
        VECTOR,
        Requirement(kind=RequirementKind.MODULE, name="search"),
    )
    assert unmet((VECTOR,), available) == ()
    assert (
        unmet((Requirement(kind=RequirementKind.MODULE, name="search", version="2"),), available)
        == ()
    )
    assert unmet((CUBE, VECTOR.model_copy(update={"version": "0.9"})), available) == (
        "extension cube is not in the working image",
        "extension vector 0.9 is not in the working image, which has 0.8.2, 0.8.7",
    )


def test_changes_between_locks() -> None:
    old = catalog(
        table("users", ["id", "email", "note", "age", "zip"], kinds={"email": ColumnKind.TEXT}),
        table(
            "posts",
            ["id", "user_id", "editor_id"],
            references=[
                ("posts_user", ("user_id",), "users", ("id",)),
                ("posts_editor", ("editor_id",), "users", ("id",)),
                ("posts_gone", ("editor_id",), "users", ("id",)),
            ],
        ),
        table("legacy", ["id"]),
    ).model_copy(
        update={
            "requirements": (
                Requirement(kind=RequirementKind.EXTENSION, name="vector", version="0.8.1"),
                Requirement(kind=RequirementKind.EXTENSION, name="old"),
                Requirement(kind=RequirementKind.EXTENSION, name="same", version="1"),
            )
        }
    )
    new = catalog(
        table(
            "users",
            ["id", "email", "zip", "age", "phone"],
            nullable=["email", "phone"],
            kinds={"email": ColumnKind.TEXT, "phone": ColumnKind.TEXT, "age": ColumnKind.DECIMAL},
        ),
        table(
            "posts",
            ["id", "user_id", "editor_id"],
            key=("id", "user_id"),
            references=[
                ("posts_user", ("user_id",), "users", ("id",)),
                ("posts_editor", ("user_id",), "users", ("id",)),
                ("posts_new", ("editor_id",), "users", ("id",)),
            ],
        ),
        table(
            "tags",
            ["id", "label", "post_id"],
            kinds={"label": ColumnKind.TEXT},
            references=[("tags_post", ("post_id",), "posts", ("id",))],
        ),
        table("bare", ["value"], key=()),
    ).model_copy(
        update={
            "requirements": (
                Requirement(kind=RequirementKind.EXTENSION, name="vector", version="0.8.2"),
                Requirement(kind=RequirementKind.EXTENSION, name="same", version="1"),
                Requirement(kind=RequirementKind.PLUGIN, name="audit"),
            )
        }
    )
    assert [str(change) for change in changes(old, new)] == [
        "added table public.bare",
        "added column public.bare.value: integer (integer) not null",
        "removed table public.legacy",
        "changed primary-key public.posts: (id, user_id), was (id)",
        (
            "changed foreign-key public.posts posts_editor:"
            " (user_id) -> public.users(id), was (editor_id) -> public.users(id)"
        ),
        "removed foreign-key public.posts posts_gone",
        "added foreign-key public.posts posts_new: (editor_id) -> public.users(id)",
        "added table public.tags",
        "added column public.tags.id: integer (integer) not null",
        "added column public.tags.label: text (text) not null",
        "added column public.tags.post_id: integer (integer) not null",
        "added primary-key public.tags: (id)",
        "added foreign-key public.tags tags_post: (post_id) -> public.posts(id)",
        "changed column public.users.email: text (text) null, was text (text) not null",
        "removed column public.users.note",
        (
            "changed column public.users.age: decimal (decimal) not null,"
            " was integer (integer) not null"
        ),
        "added column public.users.phone: text (text) null",
        "changed table public.users: column order (id, email, zip, age), was (id, email, age, zip)",
        "removed requirement extension old",
        "changed requirement extension vector: 0.8.2, was 0.8.1",
        "added requirement plugin audit",
    ]
    assert changes(new, new) == ()
    assert changes(old, old.model_copy(update={"requirements": ()}))[-1] == LockChange(
        change=Change.REMOVED, kind=ChangeKind.REQUIREMENT, object="extension vector"
    )
    versioned = Requirement(kind=RequirementKind.EXTENSION, name="v", version="1")
    unversioned = Requirement(kind=RequirementKind.EXTENSION, name="v")
    (changed,) = changes(
        old.model_copy(update={"requirements": (unversioned,)}),
        old.model_copy(update={"requirements": (versioned,)}),
    )
    assert changed.detail == "1, was no version"


def test_changes_to_objects() -> None:
    users = catalog(table("users", ["id"]))
    function = SourceObject(ref=AUDIT, fingerprint=definition_fingerprint("BEGIN END"))
    trigger = SourceObject(
        ref=ObjectRef(kind=ObjectKind.TRIGGER, namespace=("public",), name="users_audit"),
        fingerprint=definition_fingerprint("CREATE TRIGGER users_audit ..."),
        depends_on=(Dependency(table=USERS),),
    )
    before = users.model_copy(update={"objects": (function, trigger)})
    rewritten = function.model_copy(update={"fingerprint": definition_fingerprint("BEGIN; END")})
    rewired = trigger.model_copy(
        update={"depends_on": (*trigger.depends_on, Dependency(object=AUDIT))}
    )
    view = SourceObject(
        ref=ObjectRef(kind=ObjectKind.VIEW, namespace=("public",), name="recent"),
        fingerprint=definition_fingerprint("SELECT 1"),
    )
    after = users.model_copy(update={"objects": (rewritten, rewired, view)})
    assert [str(change) for change in changes(before, after)] == [
        "changed function public.audit(): its definition",
        "changed trigger public.users_audit: what it depends on",
        "added view public.recent",
    ]
    assert [str(change) for change in changes(after, users)] == [
        "removed function public.audit()",
        "removed trigger public.users_audit",
        "removed view public.recent",
    ]
    assert changes(before, before) == ()
    (plain,) = users.tables
    needing = plain.model_copy(update={"depends_on": (Dependency(object=AUDIT),)})
    needs = users.model_copy(update={"tables": (needing,)})
    assert [str(change) for change in changes(users, needs)] == [
        "changed table public.users: the objects it needs"
    ]


def test_changes_to_the_catalog_as_a_whole() -> None:
    users = catalog(table("users", ["id"]))
    other = users.model_copy(update={"engine": EngineName("other")})
    assert [str(change) for change in changes(users, other)] == [
        "changed catalog engine: other, was fake"
    ]
    # Nothing a lock lists differs, yet the fingerprints do: say so, not "no changes".
    vector = Requirement(kind=RequirementKind.EXTENSION, name="vector", version="1")
    twice = users.model_copy(update={"requirements": (vector, vector)})
    once = users.model_copy(update={"requirements": (vector,)})
    (whole,) = changes(twice, once)
    assert whole.kind is ChangeKind.CATALOG
    assert whole.object == "fingerprint"


def test_describing_changes() -> None:
    unreadable = (
        "the earlier lock could not be read (x.lock has been edited by hand): check every"
        " table and column in the new one for personal data"
    )
    assert describe_changes(None, "x.lock has been edited by hand") == (unreadable,)
    assert describe_changes(None) == (
        "no earlier lock to compare with: check every table and column in it for personal data",
    )
    assert describe_changes(()) == ("no changes from the earlier lock",)
    added = LockChange(change=Change.ADDED, kind=ChangeKind.TABLE, object="public.tags")
    assert describe_changes((added,)) == (
        "1 change(s) from the earlier lock; check new and changed columns for personal data:",
        "  added table public.tags",
    )


def test_generated_from_finds_quoted_names() -> None:
    names = [ColumnName("id"), ColumnName("email"), ColumnName("e")]
    expression = "upper(json_extract(`email`, '$.e'))"
    assert generated_from(expression, names, lambda n: f"`{n}`") == (ColumnName("email"),)


def test_ordinary_columns_leave_generated_from_out_of_the_lock() -> None:
    plain = Column(name=ColumnName("a"), type="text", kind=ColumnKind.TEXT, nullable=True)
    assert "generated_from" not in plain.model_dump()
    computed = plain.model_copy(update={"generated_from": (ColumnName("b"),)})
    assert computed.model_dump()["generated_from"] == ("b",)
    assert "derived_from" not in plain.model_dump()


def test_changes_show_a_column_becoming_unique_or_narrow() -> None:
    old = catalog(table("users", ["id", "name"], kinds={"name": ColumnKind.TEXT}))
    users = old.tables[0]
    columns = tuple(
        column.model_copy(update={"unique": True, "charset": "LATIN1"})
        if column.name == "name"
        else column
        for column in users.columns
    )
    new = old.model_copy(update={"tables": (users.model_copy(update={"columns": columns}),)})
    expected = (
        "changed column public.users.name: text (text) not null unique in LATIN1,"
        " was text (text) not null"
    )
    assert [str(change) for change in changes(old, new)] == [expected]
    assert "unique" not in users.columns[1].model_dump()


def test_changes_show_what_a_column_is_generated_from() -> None:
    old = catalog(table("users", ["id", "email", "shout"], kinds={"shout": ColumnKind.TEXT}))
    users = old.tables[0]
    columns = tuple(
        column.model_copy(update={"generated_from": (ColumnName("email"),)})
        if column.name == "shout"
        else column
        for column in users.columns
    )
    new = old.model_copy(update={"tables": (users.model_copy(update={"columns": columns}),)})
    expected = (
        "changed column public.users.shout: text (text) not null generated from (email),"
        " was text (text) not null"
    )
    assert [str(change) for change in changes(old, new)] == [expected]
    built = tuple(
        column.model_copy(update={"derived_from": (ColumnName("email"),)})
        if column.name == "shout"
        else column
        for column in users.columns
    )
    newer = old.model_copy(update={"tables": (users.model_copy(update={"columns": built}),)})
    derived = (
        "changed column public.users.shout: text (text) not null derived on some rows from"
        " (email), was text (text) not null"
    )
    assert [str(change) for change in changes(old, newer)] == [derived]


def test_what_objects_use_is_written_only_when_they_use_something(tmp_path: Path) -> None:
    path = tmp_path / "catalog.lock"
    function = SourceObject(ref=AUDIT, fingerprint=definition_fingerprint("x"))
    bare = catalog(table("users", ["id"])).model_copy(update={"objects": (function,)})
    write_lock(CatalogLock.of(bare), path)
    (written,) = json.loads(path.read_text(encoding="utf-8"))["catalog"]["objects"]
    # An object that uses nothing is written, and hashes, as before objects said.
    assert "uses" not in written
    using = bare.model_copy(
        update={"objects": (function.model_copy(update={"uses": ("vector", "cube", "cube")}),)}
    )
    assert using.fingerprint() != bare.fingerprint()
    lock = CatalogLock.of(using)
    assert lock.catalog.objects[0].uses == ("cube", "vector")
    write_lock(lock, path)
    assert read_lock(path) == lock
    (written,) = json.loads(path.read_text(encoding="utf-8"))["catalog"]["objects"]
    assert written["uses"] == ["cube", "vector"]
