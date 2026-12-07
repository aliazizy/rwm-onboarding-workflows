"""Compare schema dumps with a fresh database built from the frozen SQL.

This administrative tool never modifies the target. A uniquely named reference
DB is created on the same cluster, dumped, and dropped. Compare the auth/public
schemas including ownership, ACLs, columns/defaults, constraints, indexes,
policies, triggers, sequences, types and complete function definitions. Alembic
metadata and data (including sequence values) are deliberately excluded.
"""
import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import uuid
from functools import lru_cache

import psycopg2
from psycopg2 import extensions, sql

BASELINE = Path(__file__).resolve().parents[1] / 'alembic/versions/0001_core_schema.sql'
EXPECTED_SHA256 = '40b07e2bbbf2d10e2495f715c14b2f17b655657edda76fafc6d6edc4e1488b7b'


# Treat function bodies and quoted strings as indivisible tokens. Rewriting raw
# lines would also rewrite SQL-looking text inside a function or policy literal.
_SQL_TOKEN = re.compile(
    r"(?P<meta>^\\(?:un)?restrict [^\n]*(?:\n|$))"
    r"|(?P<space>\s+)"
    r"|(?P<comment>--[^\n]*|/\*.*?\*/)"
    r"|(?P<body>(?P<tag>\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$).*?(?P=tag))"
    r"|(?P<string>[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*')"
    r'|(?P<identifier>"(?:[^"]|"")*"|[A-Za-z_][A-Za-z_0-9$]*)'
    r"|(?P<other>.)",
    re.DOTALL | re.MULTILINE,
)


def _role_list_replacement(tokens):
    """Locate only policy TO roles or ACL grantees; leave all other SQL exact."""
    words = [token.group().upper() for token in tokens]
    if words[:2] in (["CREATE", "POLICY"], ["ALTER", "POLICY"]):
        marker = "TO"
    elif words[:1] == ["GRANT"]:
        marker = "TO"
    elif words[:1] == ["REVOKE"]:
        marker = "FROM"
    else:
        return None
    try:
        first = words.index(marker) + 1
    except ValueError:
        return None
    # A role list alternates identifiers and commas. Expressions, permission
    # lists, WITH CHECK, USING, GRANT OPTION and GRANTED BY remain untouched.
    roles = []
    index = first
    while index < len(tokens) and tokens[index].lastgroup == "identifier":
        roles.append(tokens[index].group())
        index += 1
        if index >= len(tokens) or tokens[index].group() != ",":
            break
        index += 1
    if len(roles) < 2:
        return None
    last = first + 2 * (len(roles) - 1)
    return tokens[first].start(), tokens[last].end(), ", ".join(sorted(roles))


def normalize_dump(content: str) -> str:
    """Ignore dump nonces and role order, preserving all other definitions."""
    replacements = []
    statement = []
    for token in _SQL_TOKEN.finditer(content):
        kind = token.lastgroup
        if kind == "meta":
            replacements.append((token.start(), token.end(), ""))
        elif kind not in ("space", "comment"):
            if token.group() == ";":
                replacement = _role_list_replacement(statement)
                if replacement:
                    replacements.append(replacement)
                statement = []
            else:
                statement.append(token)
    for start, end, replacement in sorted(replacements, reverse=True):
        content = content[:start] + replacement + content[end:]
    return content if content.endswith("\n") else content + "\n"


def dump_schema(dsn: str) -> str:
    executable = shutil.which('pg_dump')
    if executable is None:
        raise RuntimeError('Baseline verification requires pg_dump matching the PostgreSQL server major version')
    options = extensions.parse_dsn(dsn)
    env = dict(os.environ)
    password = options.pop('password', None)
    if password is not None:
        env['PGPASSWORD'] = password
    # Keep passwords out of the command line and never include stderr (which can
    # contain connection details) in public-facing exceptions.
    safe_dsn = extensions.make_dsn(**options)
    result = subprocess.run(
        [executable, '--dbname', safe_dsn, '--no-password', '--schema-only',
         '--schema=public', '--schema=auth', '--no-comments'],
        env=env, capture_output=True, text=True, timeout=60,
    )
    if result.returncode:
        raise RuntimeError('pg_dump failed; check connectivity, privileges and PostgreSQL client/server compatibility')
    return normalize_dump(result.stdout)


@lru_cache(maxsize=4)
def reference_schema(admin_dsn: str, baseline_hash: str, server_version: int) -> str:
    """Cache only the generated reference, never the target's schema snapshot."""
    name = 'brades_verify_reference_' + uuid.uuid4().hex
    options = extensions.parse_dsn(admin_dsn)
    options['dbname'] = 'postgres'
    reference_options = dict(options, dbname=name)
    admin = psycopg2.connect(**options)
    admin.autocommit = True
    created = False
    try:
        with admin.cursor() as cur:
            cur.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(name)))
            created = True
        conn = psycopg2.connect(**reference_options)
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(BASELINE.read_text(encoding='utf-8'))
        finally:
            conn.close()
        return dump_schema(extensions.make_dsn(**reference_options))
    finally:
        try:
            if created:
                with admin.cursor() as cur:
                    # Delete only the reference DB created by this invocation.
                    cur.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
        finally:
            admin.close()


def verify_schema(dsn: str) -> None:
    baseline_hash = hashlib.sha256(BASELINE.read_bytes()).hexdigest()
    if baseline_hash != EXPECTED_SHA256:
        raise RuntimeError('Frozen baseline checksum mismatch; refusing verification')
    conn = psycopg2.connect(dsn)
    try:
        version = conn.server_version
        with conn.cursor() as cur:
            cur.execute("SELECT EXISTS(SELECT 1 FROM pg_namespace WHERE nspname='auth')")
            if not cur.fetchone()[0]:
                raise RuntimeError('Missing required schemas: auth')
    finally:
        conn.close()
    admin_options = dict(extensions.parse_dsn(dsn), dbname='postgres')
    expected = reference_schema(extensions.make_dsn(**admin_options), baseline_hash, version)
    actual = dump_schema(dsn)
    if actual != expected:
        # Avoid dumping function bodies, identifiers or other schema content to
        # logs. Fingerprints give stable diagnostics without exposing SQL.
        expected_hash = hashlib.sha256(expected.encode()).hexdigest()
        actual_hash = hashlib.sha256(actual.encode()).hexdigest()
        raise RuntimeError('Baseline schema drift: definition or permission mismatch '
                           f'(expected {expected_hash}, found {actual_hash}); refusing to stamp')
