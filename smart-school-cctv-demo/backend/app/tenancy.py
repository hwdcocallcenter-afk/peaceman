"""Tenant isolation (docs/CLOUD_ARCHITECTURE.md section 3.2). Three layers:

1. The organization comes only from the signed session cookie and is bound to the database Session (``session.info``).
2. Every ORM select/update/delete on a tenant table gets ``organization_id = <session org>``; every insert is stamped with
   it; writes that change another tenant's rows, or point at another tenant's rows, are refused before they reach the
   database. A session with no organization that is not marked ``system`` refuses tenant tables altogether (default-deny).
3. On Postgres, row-level security repeats the rule inside the database, so a mistake in layer 2 returns no rows.

``system`` sessions are for startup maintenance and the camera workers only; they see every tenant. They exist until
camera processing moves to the per-school edge gateway.
"""
import logging
from typing import Optional

from sqlalchemy import Table, event, inspect, text
from sqlalchemy.orm import Session, with_loader_criteria
from sqlalchemy.sql import visitors

from .db import AuditLog, Base, TenantMixin

log = logging.getLogger("app")


class TenantError(RuntimeError):
    pass


class TenantContextError(TenantError):
    """A tenant table was touched by a session that has no organization and is not a system session."""


class CrossTenantError(TenantError):
    """A write tried to change, or reference, another organization's data."""


_installed = False
_PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
         "OR current_setting('app.system', true) = 'on')")


def tenant_classes() -> list[type]:
    return [m.class_ for m in Base.registry.mappers if issubclass(m.class_, TenantMixin)]


def tenant_tables() -> list[str]:
    return sorted(c.__tablename__ for c in tenant_classes())


def _table_classes() -> dict[str, type]:
    return {m.class_.__tablename__: m.class_ for m in Base.registry.mappers if hasattr(m.class_, "__tablename__")}


def _scope(session: Session) -> tuple[Optional[int], bool]:
    return session.info.get("org_id"), bool(session.info.get("system"))


def _tenant_tables_in(statement) -> set[str]:
    names = {c.__tablename__ for c in tenant_classes()}
    return {el.name for el in visitors.iterate(statement) if isinstance(el, Table) and el.name in names}


def _on_execute(state) -> None:
    org, system = _scope(state.session)
    if system or state.is_insert:
        return
    touched = _tenant_tables_in(state.statement)
    if not touched:
        return
    if org is None:
        raise TenantContextError("No organization bound to this session; tenant data is not accessible.")
    if not state.is_orm_statement:  # a bare Table (Model.__table__) is invisible to the ORM filter: refuse, never leak
        raise TenantContextError(f"Statement uses {sorted(touched)} as a bare table; reference the mapped class instead.")
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(
            with_loader_criteria(TenantMixin, lambda cls: cls.organization_id == org, include_aliases=True))


def _parents(session: Session, obj) -> list:
    """Tenant rows this object points at: loaded relationship targets plus rows named by foreign-key values."""
    ins = inspect(obj)
    mapper, found = ins.mapper, []
    tcls = _table_classes()
    for rel in mapper.relationships:
        if issubclass(rel.mapper.class_, TenantMixin) and rel.direction.name == "MANYTOONE":
            val = ins.attrs[rel.key].loaded_value
            if isinstance(val, TenantMixin):
                found.append(val)
    for fk in mapper.local_table.foreign_keys:
        pcls = tcls.get(fk.column.table.name)
        if pcls is None or not issubclass(pcls, TenantMixin):
            continue
        val = getattr(obj, mapper.get_property_by_column(fk.parent).key, None)
        if val is not None:
            with session.no_autoflush:
                parent = session.get(pcls, val)
            found.append(parent if parent is not None else ("missing", pcls.__name__, val))
    return found


def _on_flush(session: Session, flush_context, instances) -> None:
    org, system = _scope(session)
    new = [o for o in session.new if isinstance(o, TenantMixin)]
    dirty = [o for o in session.dirty if isinstance(o, TenantMixin)]
    gone = [o for o in session.deleted if isinstance(o, TenantMixin)]
    if not (new or dirty or gone):
        return
    if not system and org is None:
        raise TenantContextError("No organization bound to this session; tenant data is not writable.")
    for o in new:
        if o.organization_id is None and not system:
            o.organization_id = org
        elif o.organization_id is not None and not system and o.organization_id != org:
            raise CrossTenantError("Cannot create data for another organization.")
        if o.organization_id is None and system:  # worker/maintenance write: inherit the owner of the row it points at
            for p in _parents(session, o):
                if not isinstance(p, tuple) and p.organization_id is not None:
                    o.organization_id = p.organization_id
                    break
        if o.organization_id is None and not isinstance(o, AuditLog):
            raise CrossTenantError(f"{type(o).__name__} has no organization.")
    if system:
        return
    for o in dirty:
        if inspect(o).attrs.organization_id.history.has_changes() or o.organization_id != org:
            raise CrossTenantError("Cannot modify another organization's data.")
    for o in gone:
        if o.organization_id != org:
            raise CrossTenantError("Cannot delete another organization's data.")
    for o in new + dirty:  # a reference to another tenant's row looks like a missing row from here
        for p in _parents(session, o):
            if isinstance(p, tuple):
                raise CrossTenantError(f"{type(o).__name__} references an unknown {p[1]}.")
            if p.organization_id != org:
                raise CrossTenantError(f"{type(o).__name__} references another organization's data.")


def _on_begin(session: Session, transaction, connection) -> None:
    if connection.dialect.name != "postgresql":
        return
    org, system = _scope(session)
    connection.execute(text("SELECT set_config('app.org_id', :o, true), set_config('app.system', :s, true)"),
                       {"o": "" if org is None else str(org), "s": "on" if system else "off"})


def install() -> None:
    global _installed
    if _installed:
        return
    event.listen(Session, "do_orm_execute", _on_execute)
    event.listen(Session, "before_flush", _on_flush)
    event.listen(Session, "after_begin", _on_begin)
    _installed = True


def rls_statements() -> list[str]:
    out: list[str] = []
    for t in tenant_tables():
        out += [f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY", f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY",
                f"DROP POLICY IF EXISTS tenant_isolation ON {t}",
                f"CREATE POLICY tenant_isolation ON {t} USING {_PRED} WITH CHECK {_PRED}"]
    return out


def rls_enforced(engine) -> bool:
    """False when the connecting role is a superuser or has BYPASSRLS: policies then exist but do nothing."""
    with engine.connect() as c:
        return not c.execute(text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")).scalar()


def apply_rls(engine) -> None:
    with engine.begin() as conn:
        for stmt in rls_statements():
            conn.execute(text(stmt))
    if not rls_enforced(engine):
        log.warning("Postgres row-level security is NOT enforced for this database role (superuser/BYPASSRLS). "
                    "Application-level tenant scoping still applies; connect as a plain role in production.")
