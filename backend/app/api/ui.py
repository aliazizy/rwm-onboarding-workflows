"""Sign-in screen, tenant-selection screen, and authenticated workspace UI routes."""
import html
import hmac
import secrets
from typing import Dict
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from backend.app.auth.authorization import (
    CaseAuthorizationError,
    ResourceNotFoundError,
    list_authorized_cases,
    list_authorized_engagements,
)
from backend.app.auth.dependencies import (
    clear_auth_cookies,
    get_optional_session,
    generate_anonymous_csrf_token,
    verify_anonymous_csrf_token,
    set_auth_cookies,
)
from backend.app.auth.passwords import hash_password, verify_password
from backend.app.auth.resolvers import resolve_user_access
from backend.app.auth.service import (
    AuthenticationError,
    LoginThrottledError,
    authenticate_or_register_invitee,
    create_session,
    revoke_session,
    set_session_active_tenant,
    sign_in,
)
from backend.app.config import get_settings
from backend.app.db.pools import get_app_connection, get_auth_connection, pool_manager
from backend.app.intake.service import get_case_intake, save_intake_draft
from backend.app.invitations.service import (
    accept_invitation,
    resolve_invitation_token,
)
from backend.app.ui_assets import SafeHTML, load_css, render_template

router = APIRouter(tags=["ui"])

BASE_CSS = load_css("base.css")


async def _parse_form(request: Request) -> Dict[str, str]:
    body = (await request.body()).decode("utf-8", errors="replace")
    parsed = parse_qs(body, keep_blank_values=True)
    return {k: v[0] if v else "" for k, v in parsed.items()}


def _render_login_page(error_message: str = "", info_message: str = "", email_value: str = "", csrf_token: str = "") -> str:
    err_html = (
        f'<div class="alert alert-error" role="alert" id="login-error">{html.escape(error_message)}</div>'
        if error_message
        else '<div class="alert alert-error" role="alert" id="login-error" style="display:none"></div>'
    )
    info_html = (
        f'<div class="alert alert-info" role="status">{html.escape(info_message)}</div>'
        if info_message
        else ""
    )
    return render_template(
        "login.html",
        {
            "INFO_HTML": SafeHTML(info_html),
            "ERR_HTML": SafeHTML(err_html),
            "CSRF_TOKEN": csrf_token,
            "EMAIL_VALUE": email_value,
        },
    )


@router.get("/", include_in_schema=False)
def root_redirect(request: Request) -> Response:
    session = get_optional_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if session.active_tenant_id:
        return RedirectResponse(url="/workspace", status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse(url="/select-tenant", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/login", response_class=HTMLResponse)
def get_login_screen(request: Request) -> Response:
    session = get_optional_session(request)
    if session is not None:
        target = "/workspace" if session.active_tenant_id else "/select-tenant"
        return RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)

    error_msg = request.query_params.get("error", "")
    info_msg = request.query_params.get("notice", "")
    settings = get_settings()
    token = generate_anonymous_csrf_token(settings.SECRET_KEY, secrets.token_urlsafe(32))
    response = HTMLResponse(content=_render_login_page(error_message=error_msg, info_message=info_msg, csrf_token=token))
    response.set_cookie(
        key="brades_login_csrf", value=token, httponly=True,
        secure=settings.COOKIE_SECURE or settings.APP_ENV in ("staging", "production"),
        samesite="strict", path="/login", max_age=1800,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/login", response_class=HTMLResponse)
def post_login_screen(request: Request, form: Dict[str, str] = Depends(_parse_form)) -> Response:
    token = form.get("csrf_token", "")
    cookie_token = request.cookies.get("brades_login_csrf", "")
    if not (token and token.isascii() and cookie_token and cookie_token.isascii() and hmac.compare_digest(token, cookie_token)
            and verify_anonymous_csrf_token(get_settings().SECRET_KEY, token)):
        return HTMLResponse(content="Missing or invalid login CSRF token", status_code=403)
    email = (form.get("email") or "").strip()
    password = form.get("password") or ""
    ip_addr = request.client.host if request.client and request.client.host else ""
    user_agent = request.headers.get("user-agent", "")

    try:
        result = sign_in(
            email=email,
            password=password,
            ip_address=ip_addr,
            user_agent=user_agent,
        )
    except LoginThrottledError as exc:
        return HTMLResponse(
            content=_render_login_page(error_message=str(exc), email_value=email, csrf_token=token),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    except AuthenticationError as exc:
        code = (
            status.HTTP_403_FORBIDDEN
            if exc.code == "ACCOUNT_SUSPENDED"
            else status.HTTP_401_UNAUTHORIZED
        )
        return HTMLResponse(
            content=_render_login_page(error_message=exc.message, email_value=email, csrf_token=token),
            status_code=code,
        )

    redirect = RedirectResponse(url="/select-tenant", status_code=status.HTTP_303_SEE_OTHER)
    redirect.delete_cookie("brades_login_csrf", path="/login")
    set_auth_cookies(
        response=redirect,
        raw_session_token=result.raw_session_token,
        csrf_token=result.session.csrf_token,
    )
    return redirect


@router.get("/select-tenant", response_class=HTMLResponse)
def get_tenant_selection_screen(request: Request) -> Response:
    session = get_optional_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    access = resolve_user_access(session.user_id)
    error_msg = request.query_params.get("error", "")
    err_html = (
        f'<div class="alert alert-error" role="alert">{html.escape(error_msg)}</div>'
        if error_msg
        else ""
    )

    cards_html = []
    for t in access.tenants:
        is_current = t.tenant_id == session.active_tenant_id
        active_cls = " card-active" if is_current else ""
        badges = []
        if t.has_staff_membership:
            for r in t.staff_roles:
                badges.append(f'<span class="badge">Staff: {html.escape(r)}</span>')
            if t.staff_team_scope:
                badges.append(f'<span class="badge">Scope: {html.escape(t.staff_team_scope)}</span>')
        if t.portal_grant_count > 0:
            badges.append(
                f'<span class="badge badge-client">Client Portal ({t.portal_grant_count} engagement{"s" if t.portal_grant_count != 1 else ""})</span>'
            )

        badge_block = f'<div class="badge-row">{"".join(badges)}</div>' if badges else ""
        btn_label = "Continue in Tenant" if is_current else "Select Tenant"

        cards_html.append(
            f"""
            <article class="card{active_cls}" data-tenant-id="{html.escape(t.tenant_id)}">
              <div>
                <h2>{html.escape(t.trade_name)}</h2>
                <p style="color:var(--text-muted);font-size:0.86rem;">
                  {html.escape(t.legal_name)} · {html.escape(t.jurisdiction_code)}
                </p>
                {badge_block}
              </div>
              <form method="post" action="/select-tenant">
                <input type="hidden" name="csrf_token" value="{html.escape(session.csrf_token)}" />
                <input type="hidden" name="tenant_id" value="{html.escape(t.tenant_id)}" />
                <button type="submit" class="btn btn-primary">{btn_label}</button>
              </form>
            </article>
            """
        )

    if not cards_html:
        tenants_section = """
        <div class="alert alert-info" id="no-tenants-banner">
          No active tenant memberships or client portal grants are currently assigned to your account.
        </div>
        """
    else:
        tenants_section = f'<div class="grid" id="tenant-list">{"".join(cards_html)}</div>'

    page = render_template(
        "select_tenant.html",
        {
            "CSRF_TOKEN": session.csrf_token,
            "AUTH_EMAIL": session.auth_email,
            "ERR_HTML": SafeHTML(err_html),
            "TENANTS_SECTION": SafeHTML(tenants_section),
        },
    )
    return HTMLResponse(content=page)


@router.post("/select-tenant", response_class=HTMLResponse)
def post_tenant_selection_screen(request: Request, form: Dict[str, str] = Depends(_parse_form)) -> Response:
    session = get_optional_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    csrf_token = (form.get("csrf_token") or request.headers.get("X-CSRF-Token") or "").strip()
    if not csrf_token or not hmac.compare_digest(csrf_token, session.csrf_token):
        return HTMLResponse(
            content="CSRF validation failed",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    tenant_id = (form.get("tenant_id") or "").strip()
    if not tenant_id:
        return RedirectResponse(
            url="/select-tenant?error=" + quote("Please choose a tenant."),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    access = resolve_user_access(session.user_id, tenant_id=tenant_id)
    if not access.is_authorized_for_tenant(tenant_id):
        return HTMLResponse(
            content="Not authorized to access the requested tenant",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    set_session_active_tenant(session.session_id, tenant_id)
    return RedirectResponse(url="/workspace", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/logout", response_class=HTMLResponse)
def post_logout_screen(request: Request, form: Dict[str, str] = Depends(_parse_form)) -> Response:
    session = get_optional_session(request)
    if session is None:
        redirect = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
        clear_auth_cookies(redirect)
        return redirect

    csrf_token = (form.get("csrf_token") or request.headers.get("X-CSRF-Token") or "").strip()
    if not csrf_token or not hmac.compare_digest(csrf_token, session.csrf_token):
        return HTMLResponse(
            content="CSRF validation failed",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    revoke_session(session_id=session.session_id, reason="LOGOUT")
    redirect = RedirectResponse(
        url="/login?notice=" + quote("You have been signed out."),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    clear_auth_cookies(redirect)
    return redirect


@router.get("/workspace", response_class=HTMLResponse)
def get_workspace_screen(request: Request) -> Response:
    session = get_optional_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    tenant_id = session.active_tenant_id
    if not tenant_id:
        return RedirectResponse(url="/select-tenant", status_code=status.HTTP_303_SEE_OTHER)

    with pool_manager.tenant_transaction(user_id=session.user_id, tenant_id=tenant_id) as conn:
        access = resolve_user_access(session.user_id, tenant_id=tenant_id, conn=conn)
        if not access.is_authorized_for_tenant(tenant_id):
            return RedirectResponse(
                url="/select-tenant?error=" + quote("Your access to that tenant is no longer active."),
                status_code=status.HTTP_303_SEE_OTHER,
            )

        tenant_summary = access.tenants[0]
        engagements = list_authorized_engagements(conn)
        cases = list_authorized_cases(conn)

    eng_rows = "".join(
        f"""
        <tr data-engagement-id="{html.escape(e['engagement_id'])}">
          <td>{html.escape(e['engagement_name'])}</td>
          <td>{html.escape(e['party_display_name'])} ({html.escape(e['party_type'])})</td>
          <td>{html.escape(e['industry_module'])}</td>
          <td><span class="badge">{html.escape(e['status'])}</span></td>
          <td>{html.escape(e['access_actor_type'])}</td>
        </tr>
        """
        for e in engagements
    ) or '<tr><td colspan="5" style="color:var(--text-muted);">No authorized engagements found.</td></tr>'

    case_rows = "".join(
        f"""
        <tr data-case-id="{html.escape(c['case_id'])}">
          <td>
            <code>{html.escape(c['case_id'])}</code>
            {f'<span class="badge" style="background:#0284c7;margin-left:0.4rem;">Intake-Only</span>' if c.get('is_intake_only') else ''}
          </td>
          <td>{html.escape(c['party_display_name'])}</td>
          <td>{html.escape(c['engagement_name'])}</td>
          <td><span class="badge">{html.escape(c['case_state'])}</span> (rev {c['case_revision']})</td>
          <td>{html.escape(c['assigned_operator_id'] or 'Unassigned')}</td>
          <td>
            <a href="/intake/{html.escape(c['case_id'])}" class="btn btn-secondary" style="padding:0.25rem 0.6rem;font-size:0.8rem;">Open Intake</a>
          </td>
        </tr>
        """
        for c in cases
    ) or '<tr><td colspan="6" style="color:var(--text-muted);">No authorized onboarding cases found.</td></tr>'

    review_queue_link = (
        '<a class="btn btn-secondary" href="/document-reviews">Document review queue</a>'
        if access.get_staff_membership(tenant_id)
        else ""
    )
    page = render_template(
        "workspace.html",
        {
            "CSRF_TOKEN": session.csrf_token,
            "TRADE_NAME": tenant_summary.trade_name,
            "TENANT_ID": tenant_summary.tenant_id,
            "LEGAL_NAME": tenant_summary.legal_name,
            "AUTH_EMAIL": session.auth_email,
            "JURISDICTION_CODE": tenant_summary.jurisdiction_code,
            "REVIEW_QUEUE_LINK": SafeHTML(review_queue_link),
            "ENG_ROWS": SafeHTML(eng_rows),
            "CASE_ROWS": SafeHTML(case_rows),
        },
    )
    return HTMLResponse(content=page)


@router.get("/invite/{token}", response_class=HTMLResponse)
def get_invite_screen(token: str, request: Request) -> Response:
    """Branded invitation landing screen for client onboarding."""
    with get_app_connection() as conn:
        invitation = resolve_invitation_token(conn, token)

    if not invitation:
        return HTMLResponse(
            content=render_template("invite_invalid.html", {}),
            status_code=status.HTTP_404_NOT_FOUND,
        )

    if invitation["is_expired"] or invitation["status"] != "Issued":
        status_label = "expired" if invitation["is_expired"] else invitation["status"].lower()
        return HTMLResponse(
            content=render_template("invite_inactive.html", {"STATUS_LABEL": status_label}),
            status_code=status.HTTP_410_GONE,
        )

    trade_name = invitation["tenant_trade_name"] or invitation["tenant_legal_name"]
    recipient_email = invitation["recipient_email"]
    session = get_optional_session(request)

    action_content = ""
    if session:
        if session.auth_email.lower() == recipient_email.lower():
            action_content = f"""
            <form method="post" action="/invite/{html.escape(token)}/accept">
              <input type="hidden" name="csrf_token" value="{html.escape(session.csrf_token)}" />
              <button type="submit" class="btn btn-primary" style="width:100%;margin-top:1.5rem;" id="accept-invite-btn">
                Accept Invitation & Begin Onboarding
              </button>
            </form>
            """
        else:
            action_content = f"""
            <div style="background:rgba(245,158,11,0.1);border:1px solid var(--amber);padding:1rem;border-radius:8px;margin-top:1.5rem;">
              <p style="color:var(--amber);font-size:0.9rem;">
                You are currently signed in as <strong>{html.escape(session.auth_email)}</strong>.<br>
                This invitation is for <strong>{html.escape(recipient_email)}</strong>.<br>
                Please sign out first to accept this invitation.
              </p>
              <form method="post" action="/logout" style="margin-top:0.75rem;">
                <input type="hidden" name="csrf_token" value="{html.escape(session.csrf_token)}" />
                <button type="submit" class="btn btn-secondary">Sign Out</button>
              </form>
            </div>
            """
    else:
        registration_csrf = generate_anonymous_csrf_token(
            f"{get_settings().SECRET_KEY}:invite:{token}", secrets.token_urlsafe(32),
        )
        action_content = f"""
        <form method="post" action="/invite/{html.escape(token)}/register-and-accept" style="margin-top:1.5rem;">
          <input type="hidden" name="csrf_token" value="{html.escape(registration_csrf)}" />
          <div class="field">
            <label for="password">Create a Password (min 8 characters)</label>
            <input type="password" id="password" name="password" required minlength="8" placeholder="••••••••••••" />
          </div>
          <button type="submit" class="btn btn-primary" style="width:100%;margin-top:1rem;" id="register-accept-btn">
            Register & Accept Invitation
          </button>
        </form>
        """

    page = render_template(
        "invite.html",
        {
            "TRADE_NAME": trade_name,
            "RECIPIENT_EMAIL": recipient_email,
            "EXPIRES_AT": invitation["expires_at"] or "",
            "ACTION_CONTENT": SafeHTML(action_content),
        },
    )
    response = HTMLResponse(content=page)
    response.headers["Cache-Control"] = "no-store"
    if session is None:
        settings = get_settings()
        response.set_cookie(
            key="brades_invite_csrf", value=registration_csrf, httponly=True,
            secure=settings.COOKIE_SECURE or settings.APP_ENV in ("staging", "production"),
            samesite="strict", path=f"/invite/{token}", max_age=1800,
        )
    return response


@router.post("/invite/{token}/accept", response_class=HTMLResponse)
def post_invite_accept(token: str, request: Request, form: Dict[str, str] = Depends(_parse_form)) -> Response:
    session = get_optional_session(request)
    if session is None:
        return RedirectResponse(url=f"/invite/{token}", status_code=status.HTTP_303_SEE_OTHER)

    csrf_token = (form.get("csrf_token") or "").strip()
    if not csrf_token or not hmac.compare_digest(csrf_token, session.csrf_token):
        return HTMLResponse(content="CSRF validation failed", status_code=status.HTTP_403_FORBIDDEN)

    with get_app_connection() as conn:
        invitation = resolve_invitation_token(conn, token)
        if not invitation:
            return HTMLResponse(content="Invitation not found", status_code=status.HTTP_404_NOT_FOUND)

        tenant_id = invitation["tenant_id"]
        invitation_id = invitation["invitation_id"]
        case_id = invitation["case_id"]

    # Accept invitation under tenant context
    with pool_manager.tenant_transaction(user_id=session.user_id, tenant_id=tenant_id) as conn:
        result = accept_invitation(conn, invitation_id)
    if result.get("status") == "EXPIRED":
        return HTMLResponse(content="Invitation has expired", status_code=410)
    set_session_active_tenant(session.session_id, tenant_id)

    return RedirectResponse(url=f"/intake/{case_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/invite/{token}/register-and-accept", response_class=HTMLResponse)
def post_invite_register(token: str, request: Request, form: Dict[str, str] = Depends(_parse_form)) -> Response:
    supplied_csrf = form.get("csrf_token", "")
    cookie_csrf = request.cookies.get("brades_invite_csrf", "")
    if not (
        supplied_csrf and supplied_csrf.isascii() and cookie_csrf and cookie_csrf.isascii()
        and hmac.compare_digest(supplied_csrf, cookie_csrf)
        and verify_anonymous_csrf_token(f"{get_settings().SECRET_KEY}:invite:{token}", supplied_csrf)
    ):
        return HTMLResponse(content="Missing or invalid invitation CSRF token", status_code=403)

    password = form.get("password") or ""
    if len(password) < 8:
        return HTMLResponse(content="Password must be at least 8 characters", status_code=status.HTTP_400_BAD_REQUEST)

    with get_app_connection() as conn:
        invitation = resolve_invitation_token(conn, token)
        if not invitation:
            return HTMLResponse(content="Invitation not found", status_code=status.HTTP_404_NOT_FOUND)

        recipient_email = invitation["recipient_email"]
        tenant_id = invitation["tenant_id"]
        invitation_id = invitation["invitation_id"]
        case_id = invitation["case_id"]

    # Authenticate existing account (with shared login throttling) or create new account
    try:
        user_id = authenticate_or_register_invitee(
            email=recipient_email,
            password=password,
            ip_address=request.client.host if request.client and request.client.host else "",
        )
    except LoginThrottledError as exc:
        return HTMLResponse(
            content=str(exc),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    except AuthenticationError as exc:
        status_code = (
            status.HTTP_403_FORBIDDEN
            if exc.code == "ACCOUNT_SUSPENDED"
            else status.HTTP_401_UNAUTHORIZED
        )
        return HTMLResponse(content="Authentication failed", status_code=status_code)

    # Accept invitation
    with pool_manager.tenant_transaction(user_id=user_id, tenant_id=tenant_id) as app_conn:
        result = accept_invitation(app_conn, invitation_id)
    if result.get("status") == "EXPIRED":
        return HTMLResponse(content="Invitation has expired", status_code=410)

    with get_auth_connection() as auth_conn:
        session_info = create_session(auth_conn, user_id=user_id, active_tenant_id=tenant_id)
        auth_conn.commit()

    redirect = RedirectResponse(url=f"/intake/{case_id}", status_code=status.HTTP_303_SEE_OTHER)
    redirect.delete_cookie("brades_invite_csrf", path=f"/invite/{token}")
    set_auth_cookies(redirect, session_info.raw_token, session_info.csrf_token)
    return redirect


@router.get("/intake/{case_id}", response_class=HTMLResponse)
def get_intake_screen(case_id: str, request: Request) -> Response:
    """Configurable multi-step wealth intake wizard screen."""
    session = get_optional_session(request)
    if session is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    tenant_id = session.active_tenant_id
    if not tenant_id:
        return RedirectResponse(url="/select-tenant", status_code=status.HTTP_303_SEE_OTHER)

    try:
        with pool_manager.tenant_transaction(user_id=session.user_id, tenant_id=tenant_id) as conn:
            intake_data = get_case_intake(conn, case_id)
    except CaseAuthorizationError:
        return HTMLResponse(content="Not authorized for this case", status_code=403)
    except ResourceNotFoundError:
        return HTMLResponse(content="Case not found", status_code=404)

    schema = intake_data["schema"]
    responses_map = {(r["step_key"], r["field_key"]): r["field_value"] for r in intake_data["responses"]}
    progress = intake_data["progress"]
    pct = progress["completion_percentage"]

    assisted_banner = ""
    if intake_data["is_assisted"]:
        assisted_banner = """
        <div style="background:rgba(139,92,246,0.15);border:1px solid var(--border-accent);padding:0.75rem 1rem;border-radius:8px;margin-bottom:1.5rem;display:flex;align-items:center;gap:0.75rem;">
          <span style="font-size:1.2rem;">🤝</span>
          <p style="color:var(--text-secondary);font-size:0.9rem;">
            <strong>Operator Assistance Active</strong>: An authorized operator has assisted with updating this intake.
          </p>
        </div>
        """

    steps_html = []
    for s_idx, step in enumerate(schema.get("steps", [])):
        s_key = step["step_key"]
        fields_html = []
        for f in step.get("fields", []):
            f_key = f["field_key"]
            val = responses_map.get((s_key, f_key), "")
            val_str = html.escape(str(val)) if val is not None else ""
            req_mark = '<span style="color:var(--danger);">*</span>' if f.get("required") else ''
            help_text = f'<small style="color:var(--text-muted);display:block;margin-top:0.25rem;">{html.escape(f["help_text"])}</small>' if f.get("help_text") else ''

            if f.get("options"):
                opts = "".join(
                    f'<option value="{html.escape(opt)}" {"selected" if str(val) == opt else ""}>{html.escape(opt)}</option>'
                    for opt in f["options"]
                )
                input_field = f"""
                <select name="{s_key}.{f_key}" id="{s_key}_{f_key}" class="intake-field" data-step="{s_key}" data-field="{f_key}">
                  <option value="">-- Select --</option>
                  {opts}
                </select>
                """
            elif f.get("type") == "boolean":
                is_checked = "checked" if val is True or str(val).lower() == "true" else ""
                input_field = f"""
                <label style="display:flex;align-items:center;gap:0.5rem;cursor:pointer;">
                  <input type="checkbox" name="{s_key}.{f_key}" id="{s_key}_{f_key}" value="true" class="intake-field" data-step="{s_key}" data-field="{f_key}" {is_checked} />
                  <span>Yes, I prefer sustainable / ESG investments</span>
                </label>
                """
            else:
                input_type = "text"
                if f.get("type") in ("number", "integer"):
                    input_type = "number"
                elif f.get("type") == "email":
                    input_type = "email"
                elif f.get("type") == "date":
                    input_type = "date"
                input_field = f"""
                <input type="{input_type}" name="{s_key}.{f_key}" id="{s_key}_{f_key}" value="{val_str}" class="intake-field" data-step="{s_key}" data-field="{f_key}" />
                """

            fields_html.append(f"""
            <div class="field" style="margin-bottom:1rem;">
              <label for="{s_key}_{f_key}">{html.escape(f.get('label', f_key))} {req_mark}</label>
              {input_field}
              {help_text}
            </div>
            """)

        steps_html.append(f"""
        <div class="intake-step card" id="step-{s_key}" style="margin-bottom:1.5rem;">
          <h2 style="font-size:1.25rem;color:var(--brand-accent);margin-bottom:0.25rem;">
            Step {s_idx + 1}: {html.escape(step.get('title', s_key))}
          </h2>
          <p style="color:var(--text-muted);font-size:0.88rem;margin-bottom:1.25rem;">{html.escape(step.get('description', ''))}</p>
          <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(280px, 1fr));gap:1rem;">
            {''.join(fields_html)}
          </div>
        </div>
        """)

    all_steps_content = "".join(steps_html)

    fieldset_disabled = "disabled" if intake_data["state"] not in ("Draft", "InProgress", "ChangesRequested") else ""
    page = render_template(
        "intake.html",
        {
            "CSRF_TOKEN": session.csrf_token,
            "CASE_ID": case_id,
            "REVISION": intake_data["revision"],
            "TENANT_TRADE_NAME": intake_data["tenant_trade_name"],
            "SCHEMA_TITLE": schema.get("title", "Wealth Onboarding Intake"),
            "STATE": intake_data["state"],
            "ASSISTED_BANNER": SafeHTML(assisted_banner),
            "PCT": pct,
            "FIELDSET_DISABLED": SafeHTML(fieldset_disabled),
            "ALL_STEPS_CONTENT": SafeHTML(all_steps_content),
        },
    )
    return HTMLResponse(content=page)
