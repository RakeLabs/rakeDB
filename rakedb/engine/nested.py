"""Nested-structure helpers and UNNEST SQL macros.

A nested record can look like this (see ``docs/NESTED.md``):

    id, name,
    subscriptions[] {
      bdlRef, states[], state, subscriptionId,
      lifecycle { startTime, expiryTime, lastRenewalTime, renewalCount, timers[] ... },
      csiList[] { csiRef, csiType, state, ... },
      bcktInsts[] { bcktRef, name, bcktType, balances[] { ... }, ... },
      balances[] { ... }, ...
    }, ...

We never assume every record has identical nested structure.
"""

from __future__ import annotations

# Canonical list of nested arrays we provide first-class unnesting for.
SUBSCRIPTION_ARRAY = "subscriptions"
CSI_LIST_ARRAY = "csiList"
BCKT_INSTS_ARRAY = "bcktInsts"
BALANCES_ARRAY = "balances"
STATES_ARRAY = "states"
TIMERS_ARRAY = "timers"

# --------------------------------------------------------------------------
# SQL table-macro registration (applied per connection)
# --------------------------------------------------------------------------

# NOTE: DuckDB table macros accept scalar params; a string *path* scalar works,
# table-valued parameters do not. These macros read the source internally.
UNNEST_MACROS_SQL: tuple[str, ...] = (
    # subscriptions[]
    """
    CREATE OR REPLACE MACRO rakedb_subscriptions(src) AS TABLE
    SELECT s.*, s.subscription AS subscription
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription)
    """,
    # subscriptions[].csiList[]
    """
    CREATE OR REPLACE MACRO rakedb_csi_list(src) AS TABLE
    SELECT s.*, c.csi AS csi
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription),
         UNNEST(s.subscription.csiList) AS c(csi)
    """,
    # subscriptions[].bcktInsts[]
    """
    CREATE OR REPLACE MACRO rakedb_bckt_insts(src) AS TABLE
    SELECT s.*, b.bckt AS bckt
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription),
         UNNEST(s.subscription.bcktInsts) AS b(bckt)
    """,
    # balances (both subscriptions[].balances[] and subscriptions[].bcktInsts[].balances[])
    """
    CREATE OR REPLACE MACRO rakedb_balances(src) AS TABLE
    SELECT s.*, bal.balance AS balance
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription),
         UNNEST(s.subscription.balances) AS bal(balance)
    """,
    """
    CREATE OR REPLACE MACRO rakedb_bucket_balances(src) AS TABLE
    SELECT s.*, b.bckt AS bckt, bal.balance AS balance
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription),
         UNNEST(s.subscription.bcktInsts) AS b(bckt),
         UNNEST(b.bckt.balances) AS bal(balance)
    """,
    # lifecycle timers
    """
    CREATE OR REPLACE MACRO rakedb_lifecycle_timers(src) AS TABLE
    SELECT s.*, t.timer AS timer
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription),
         UNNEST(s.subscription.lifecycle.timers) AS t(timer)
    """,
    # states[]
    """
    CREATE OR REPLACE MACRO rakedb_states(src) AS TABLE
    SELECT s.*, st.state AS state
    FROM read_json_auto(src, format='newline_delimited', ignore_errors=true, union_by_name=true),
         UNNEST(subscriptions) AS s(subscription),
         UNNEST(s.subscription.states) AS st(state)
    """,
)

# --------------------------------------------------------------------------
# Reusable SQL fragments (for users composing their own queries)
# --------------------------------------------------------------------------

def unnest_subscriptions(source: str, *, alias: str = "subscription", parent_alias: str = "s") -> str:
    """SQL fragment: UNNEST subscriptions[] carrying parent columns."""
    return (
        f"{source}, UNNEST({parent_alias}.subscriptions) AS {alias}"
    )


def unnest_csi_list(subscription_expr: str = "s.subscription", *, alias: str = "csi") -> str:
    return f"UNNEST({subscription_expr}.csiList) AS {alias}"


def unnest_bckt_insts(subscription_expr: str = "s.subscription", *, alias: str = "bckt") -> str:
    return f"UNNEST({subscription_expr}.bcktInsts) AS {alias}"


def unnest_balances(expr: str = "s.subscription", *, alias: str = "balance") -> str:
    return f"UNNEST({expr}.balances) AS {alias}"


def path_to_sql(path: str) -> str:
    """Convert a discovered display path into a valid DuckDB SQL expression.

    Array levels (``[]``) become ``list_transform`` lambdas; struct levels become
    dotted field access. The result preserves the nested structure and can be used
    directly in a SELECT list.

    Examples::

        id
            -> id
        subscriptions[].bdlRef
            -> list_transform(subscriptions, lambda e1: e1.bdlRef)
        subscriptions[].csiList[].bcktInsts[].balances[].unit
            -> list_transform(subscriptions, lambda e1:
                 list_transform(e1.csiList, lambda e2:
                   list_transform(e2.bcktInsts, lambda e3:
                     list_transform(e3.balances, lambda e4: e4.unit))))
    """
    segments: list[tuple[str, int]] = []
    for raw in path.split("."):
        if not raw:
            continue
        arrays = raw.count("[]")
        name = raw.replace("[]", "")
        if name:
            segments.append((name, arrays))
    if not segments:
        return path

    def build(index: int, base: str, depth: int) -> str:
        name, arrays = segments[index]
        expr = f"{base}.{name}" if base else name
        has_rest = index + 1 < len(segments)

        def wrap(current: str, levels_left: int, d: int) -> str:
            if levels_left == 0:
                return build(index + 1, current, d) if has_rest else current
            d += 1
            var = f"e{d}"
            inner = wrap(var, levels_left - 1, d)
            return f"list_transform({current}, lambda {var}: {inner})"

        return wrap(expr, arrays, depth)

    return build(0, "", 0)

