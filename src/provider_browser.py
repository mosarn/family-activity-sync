"""Fresh Playwright contexts for staged provider adapters.

Optional private storage state is read only. Network is limited to the exact
provider hosts in family configuration; no login automation or credentials here.
"""
from __future__ import annotations

import os
import re
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from family_rsvp import Hold, Invitation
from sportadmin_adapter import read_snapshot, validate_invitation


class PlaywrightPageFactory:
    def __init__(self, hosts: tuple[str, ...], *, storage_state: Path | None = None,
                 playwright_factory=None, read_only: bool = False,
                 on_block=None, allow_read_resources: bool = False):
        if not hosts or any(not isinstance(h, str) or not re.fullmatch(r'[a-z0-9.-]+', h)
                            for h in hosts):
            raise Hold('PROVIDER_HOSTS_INVALID')
        self.hosts = frozenset(hosts)
        if type(read_only) is not bool:
            raise Hold('PROVIDER_MODE_INVALID')
        if type(allow_read_resources) is not bool:
            raise Hold('PROVIDER_MODE_INVALID')
        self.read_only = read_only
        self.allow_read_resources = allow_read_resources
        self.on_block = on_block
        self.storage_state = Path(storage_state) if storage_state else None
        if self.storage_state is not None:
            p = self.storage_state
            if (p.is_symlink() or not p.is_file() or p.stat().st_mode & 0o077
                    or p.parent.is_symlink() or p.parent.stat().st_mode & 0o077):
                raise Hold('PROVIDER_PRIVATE_SESSION_REQUIRED')
        self.playwright_factory = playwright_factory

    @contextmanager
    def __call__(self):
        if self.playwright_factory is None:
            from playwright.sync_api import sync_playwright
            factory = sync_playwright
        else:
            factory = self.playwright_factory
        with factory() as pw:
            executable = os.environ.get('FAS_CHROMIUM_EXECUTABLE')
            browser = pw.chromium.launch(headless=True, **({'executable_path': executable} if executable else {}))
            kwargs = {'accept_downloads': False}
            if self.read_only:
                # Service workers can bypass context.route request interception.
                kwargs['service_workers'] = 'block'
            if self.storage_state is not None:
                kwargs['storage_state'] = str(self.storage_state)
            context = browser.new_context(**kwargs)
            blocked = None
            def report_block(reason, url, method, resource_type):
                if self.on_block is not None:
                    try:
                        self.on_block('CONTEXT_ROUTE_026', reason, url,
                                      method, resource_type)
                    except BaseException:
                        pass  # Diagnostics must never weaken the abort path.

            def route_request(route):
                nonlocal blocked
                target = urlsplit(route.request.url)
                if self.read_only and self.allow_read_resources:
                    # The selected personal entry and final panel are checked by the adapter.
                    # Passive page resources must not prevent that inspection.
                    if route.request.method in {'GET', 'HEAD'}:
                        route.continue_()
                    else:
                        blocked = blocked or 'PROVIDER_READ_REQUIRES_WRITE'
                        report_block('METHOD_NOT_READ', route.request.url,
                                     route.request.method, route.request.resource_type)
                        route.abort()
                elif target.scheme != 'https' or target.hostname not in self.hosts:
                    if self.read_only:
                        blocked = blocked or 'PROVIDER_HOST_BLOCKED'
                        report_block('SCHEME_NOT_HTTPS' if target.scheme != 'https'
                                     else 'HOST_NOT_ALLOWED', route.request.url,
                                     route.request.method, route.request.resource_type)
                    route.abort()
                elif self.read_only and route.request.method != 'GET':
                    blocked = blocked or 'PROVIDER_READ_REQUIRES_WRITE'
                    report_block('METHOD_NOT_GET', route.request.url,
                                 route.request.method, route.request.resource_type)
                    route.abort()
                else:
                    route.continue_()

            def block_websocket(ws):
                nonlocal blocked
                blocked = blocked or 'PROVIDER_READ_CHANNEL_BLOCKED'
                report_block('WEBSOCKET_BLOCKED', getattr(ws, 'url', ''),
                             'WEBSOCKET', 'websocket')
                ws.close()

            try:
                context.route('**/*', route_request)
                if self.read_only:
                    route_web_socket = getattr(context, 'route_web_socket', None)
                    if not callable(route_web_socket):
                        raise Hold('PROVIDER_READ_TRANSPORT_UNAVAILABLE')
                    route_web_socket('**/*', block_websocket)
                page = context.new_page()
                yield page
            finally:
                context.close()
                browser.close()
                if blocked is not None:
                    raise Hold(blocked)


class SportAdminBrowser:
    """Production B4 tab/hydration pattern adapted to the staged strict parser."""
    def __init__(self, config, page_factory):
        self.config, self.page_factory = config, page_factory
        self._selected = None
        self._attempted = False

    def _read(self, page, invitation: Invitation):
        if not validate_invitation(self.config, invitation):
            raise Hold('PERSONAL_PAGE_UNVERIFIED')
        page.goto(invitation.personal_url, wait_until='domcontentloaded', timeout=20000)
        if page.url != invitation.personal_url:
            raise Hold('PERSONAL_PAGE_UNVERIFIED')
        heading = invitation.activity.rsplit(':', 1)[-1].strip()
        page.get_by_role('heading', name=heading, exact=True).wait_for(state='visible', timeout=15000)
        member = page.locator('.username').inner_text().strip()
        team = next(t for t in self.config.teams if t.team_id == invitation.team_id)
        if member != team.member_name:
            raise Hold('PERSONAL_MEMBER_UNVERIFIED')
        tabs = []
        tablist = page.get_by_role('tablist')
        if tablist.count() != 1:
            raise Hold('PERSONAL_STATUS_UNVERIFIED')
        page.wait_for_function("""() => {
            const t=[...document.querySelectorAll('[role="tablist"] button')];
            return t.length===3 && t.every(x=>!x.disabled);
        }""", timeout=45000)
        for label in ('Ej svarat', 'Kommer ej', 'Kommer'):
            tab = tablist.get_by_role('button', name=re.compile('^' + re.escape(label) + r'\s*\('))
            if tab.count() != 1:
                raise Hold('PERSONAL_STATUS_UNVERIFIED')
            tab.click(timeout=15000)
            page.wait_for_function("""label => {
                const tabs=[...document.querySelectorAll('[role=\"tablist\"] button')];
                const selected=tabs.filter(t=>t.classList.contains('selected'));
                if(selected.length!==1 || !selected[0].textContent.trim().startsWith(label+' (')) return false;
                const count=selected[0].textContent.match(/\\((\\d+)\\/(\\d+)\\)/);
                const panels=[...document.querySelectorAll('[role=\"tabpanel\"]')]
                  .filter(p=>p.getClientRects().length>0 && getComputedStyle(p).visibility==='visible');
                return count && panels.length===1 &&
                  panels[0].querySelectorAll('.attendee-name').length===Number(count[1])+Number(count[2]);
            }""", arg=label, timeout=10000)
            panel = page.get_by_role('tabpanel')
            if panel.count() != 1:
                raise Hold('PERSONAL_STATUS_UNVERIFIED')
            members = panel.locator('.attendee-name').all_inner_texts()
            tabs.append({'label': label, 'members': [m.strip() for m in members],
                         'count': len(members)})
        controls = {key: page.get_by_role('button', name=name, exact=True).is_enabled()
                    for key, name in (('yes', 'Kommer'), ('no', 'Kommer ej'), ('save', 'Spara'))}
        return {'final_url': page.url, 'member_name': member, 'heading': heading,
                'page_text': page.locator('body').inner_text(), 'tabs': tabs,
                'controls': controls}

    def snapshot(self, invitation: Invitation):
        with self.page_factory() as page:
            return self._read(page, invitation)

    def select(self, invitation: Invitation, decision: str, comment: str):
        if self._selected is not None or self._attempted or decision not in {'YES', 'NO'}:
            raise Hold('PROVIDER_SELECTION_BLOCKED')
        manager = self.page_factory()
        page = manager.__enter__()
        try:
            raw = self._read(page, invitation)
            observation = read_snapshot(self.config, invitation, **raw)
            if observation.status != 'PENDING' or not observation.controls:
                raise Hold('PROVIDER_STATE_UNVERIFIED')
            page.get_by_role('button', name='Kommer' if decision == 'YES' else 'Kommer ej',
                             exact=True).click(timeout=10000)
            if comment:
                field = page.get_by_role('textbox')
                if field.count() != 1:
                    raise Hold('COMMENT_CONTROL_UNVERIFIED')
                field.fill(comment, timeout=10000)
            self._selected = (manager, page, invitation.question_id)
        except Exception:
            manager.__exit__(None, None, None)
            raise

    def save(self, invitation: Invitation):
        selected = self._selected
        if selected is None or selected[2] != invitation.question_id or self._attempted:
            raise Hold('PROVIDER_SAVE_BLOCKED')
        self._attempted = True
        self._selected = None
        manager, page, _ = selected
        try:
            button = page.get_by_role('button', name='Spara', exact=True)
            if button.count() != 1 or not button.is_enabled():
                raise Hold('PROVIDER_SAVE_UNVERIFIED')
            button.click(timeout=10000)
        finally:
            manager.__exit__(None, None, None)
