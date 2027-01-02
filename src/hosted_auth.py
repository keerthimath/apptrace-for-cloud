"""Hosted mode's sign-in with Microsoft Entra ID, using Microsoft's MSAL library.

The browser holds a random session ID in a cookie, and nothing else. Who that is, and their Azure tokens, stay in this
process's memory: never on disk, in a log, in a page or in an error. They are dropped at sign-out, after SESSION_HOURS,
after IDLE_HOURS without use, and when the process stops.

Who gets in is decided twice. Entra: the app registration should require assignment. Here: the sign-in must come from
the configured tenant and carry the app role REQUIRED_ROLE, so a registration left open to everyone still lets nobody in.

On Azure the app proves who it is with its managed identity, so there is no client secret to keep. Without one it can only
run on http://localhost, as a public client, for trying it out. Both use PKCE.
"""

import hashlib
import html
import logging
import re
import secrets
import sys
import threading
import time
import urllib.parse
import warnings

from flask import redirect, request

from azure_client import ARM, AzureError
from collect_details import DATABRICKS_RESOURCE
from hosted_jobs import SignedOut
from hosted_page import message_page
from hosted_store import GUID, Person
from repo_scan import AZURE_DEVOPS_RESOURCE

SCOPES = [ARM + '/user_impersonation']
DEVOPS_SCOPES = [AZURE_DEVOPS_RESOURCE + '/user_impersonation']  # only asked for when a repository needs it
DATABRICKS_SCOPES = [DATABRICKS_RESOURCE + '/user_impersonation']  # only after the person used Connect Databricks
REQUIRED_ROLE = 'AppTrace.User'
SESSION_HOURS, IDLE_HOURS = 10, 2
FLOW_MINUTES, MAX_FLOWS = 10, 500  # sign-ins that were started and not finished yet
CALLBACK = '/signin/callback'


class Settings:
    """Where this app runs and which registration it uses. Refuses combinations that wouldn't be safe."""

    def __init__(self, url, tenant, client_id, managed_identity=None):
        parts = urllib.parse.urlsplit(url or '')
        self.local = parts.scheme == 'http' and parts.hostname == 'localhost'
        if not (self.local or (parts.scheme == 'https' and parts.hostname)) or parts.path not in ('', '/') or parts.query \
                or parts.username is not None:
            raise ValueError('APPTRACE_URL must be https://<host>, or http://localhost:<port> to try it out')
        for name, value in (('APPTRACE_TENANT_ID', tenant), ('APPTRACE_CLIENT_ID', client_id)):
            if not GUID.fullmatch(str(value or '').lower()):  # also rules out "common" and "organizations"
                raise ValueError(f'{name} must be an ID like 00000000-0000-0000-0000-000000000000')
        if not self.local and not managed_identity:
            raise ValueError("APPTRACE_MANAGED_IDENTITY_CLIENT_ID is needed unless it runs on localhost: the app's managed "
                             'identity, trusted by the app registration')
        self.url, self.host = f'{parts.scheme}://{parts.netloc}', parts.netloc.lower()
        self.tenant, self.client_id, self.managed_identity = tenant.lower(), client_id.lower(), managed_identity


def msal_client(settings):
    """A new MSAL client with its own, empty, in-memory token cache: one for each sign-in."""
    import msal
    authority = f'https://login.microsoftonline.com/{settings.tenant}'
    if settings.local:
        return msal.PublicClientApplication(settings.client_id, authority=authority)

    def assertion():
        """A short-lived token that says "I am this managed identity", which the registration accepts as the app."""
        import requests
        identity = msal.ManagedIdentityClient(msal.UserAssignedManagedIdentity(client_id=settings.managed_identity),
                                              http_client=requests.Session())
        result = identity.acquire_token_for_client(resource='api://AzureADTokenExchange')
        if 'access_token' not in result:
            raise AzureError("The app's managed identity gave no token")
        return result['access_token']
    return msal.ConfidentialClientApplication(settings.client_id, authority=authority, client_credential={'client_assertion': assertion})


class UserTokens:
    """One sign-in's Azure tokens. MSAL renews them while the sign-in is valid."""

    def __init__(self, client, account, touch=lambda: None):
        self._client, self._account, self._touch = client, account, touch
        self._tokens, self._lock = {}, threading.Lock()  # {resource: (token, until)}

    def token(self, resource=ARM):
        scopes = {ARM: SCOPES, AZURE_DEVOPS_RESOURCE: DEVOPS_SCOPES, DATABRICKS_RESOURCE: DATABRICKS_SCOPES}.get(resource)
        if not scopes:
            raise AzureError('Hosted audits only read Azure, Azure DevOps and Databricks')
        with self._lock:
            if not self._client:
                raise SignedOut('You signed out.')
            self._touch()
            token, until = self._tokens.get(resource, (None, 0))
            if token and until - time.time() > 300:
                return token
            result = self._client.acquire_token_silent(scopes, account=self._account) or {}
            if 'access_token' not in result:
                if resource == DATABRICKS_RESOURCE:
                    raise AzureError('Databricks is not connected any more. Use Connect Databricks under New audit.')
                if resource != ARM:  # never approved for this app, or the person has no Azure DevOps: the sign-in itself is fine
                    raise AzureError("AppTrace isn't approved to read Azure DevOps as you. Add an access token instead.")
                raise SignedOut('Your sign-in ended. Sign in again.')
            self._tokens[resource] = result['access_token'], time.time() + int(result.get('expires_in') or 0)
            return result['access_token']

    def forget(self):
        with self._lock:
            client, self._client, self._tokens = self._client, None, {}
            if client:
                client.remove_account(self._account)


class Session:
    def __init__(self, person):
        self.person, self.tokens = person, None
        self.created = self.seen = time.time()

    def touch(self):
        self.seen = time.time()

    @property
    def over(self):
        now = time.time()
        return now - self.created > SESSION_HOURS * 3600 or now - self.seen > IDLE_HOURS * 3600


def safe_next(target):
    return target if re.fullmatch(r'/(ui/(all|app|map)|readme|audit|share|invite/[A-Za-z0-9_-]{43})?', target or '') else '/'


class EntraAuth:
    """The `auth` object hosted_server.create_app() needs."""
    open_paths = ('/signin', CALLBACK, '/signed-out', '/login')

    def __init__(self, settings, client_factory=msal_client):
        self.settings, self._client = settings, client_factory
        self._sessions, self._flows, self._lock = {}, {}, threading.Lock()
        prefix = '' if settings.local else '__Host-'  # browsers then accept it only over HTTPS, for this host and path /
        self.cookie, self.flow_cookie = prefix + 'apptrace', prefix + 'apptrace-signin'
        warnings.filterwarnings('ignore', message="response_mode='form_post'")  # a cross-site POST wouldn't bring the cookie
        self.on_connected = lambda person: None  # called when someone connected Databricks
        logging.getLogger('werkzeug').setLevel(logging.WARNING)  # its access log would hold sign-in codes

    # ---- what the server asks

    def person(self):
        session = self._session()
        if session:
            session.touch()
        return session and session.person

    def tokens(self):
        session = self._session()
        if not session:
            raise SignedOut('Sign in first.')
        return session.tokens

    def register(self, app):
        app.add_url_rule('/signin', 'signin', self.start)
        app.add_url_rule(CALLBACK, 'signin_callback', self.callback)
        app.add_url_rule('/connect/databricks', 'connect_databricks', self.connect)
        app.add_url_rule('/logout', 'logout', self.sign_out)
        app.add_url_rule('/signed-out', 'signed_out', self.signed_out)
        app.add_url_rule('/login', 'login', lambda: redirect('/signin?next=' + safe_next(request.args.get('next'))))

    # ---- sessions: kept under a hash of the ID, so the memory of this process doesn't hold usable cookies

    @staticmethod
    def _key(value):
        return hashlib.sha256((value or '').encode()).digest()

    def _session(self):
        self.prune()
        with self._lock:
            return self._sessions.get(self._key(request.cookies.get(self.cookie)))

    def prune(self):
        now = time.time()
        with self._lock:
            over = [self._sessions.pop(k) for k in [k for k, s in self._sessions.items() if s.over]]
            for k in [k for k, f in self._flows.items() if now - f[0] > FLOW_MINUTES * 60]:
                del self._flows[k]
        for s in over:
            s.tokens.forget()

    def _set_cookie(self, response, name, value, seconds):
        response.set_cookie(name, value, max_age=seconds, path='/', httponly=True, samesite='Lax', secure=not self.settings.local)
        return response

    # ---- the pages

    def start(self):
        client = self._client(self.settings)
        flow = client.initiate_auth_code_flow(SCOPES, redirect_uri=self.settings.url + CALLBACK,
                                              **({'prompt': 'select_account'} if request.args.get('switch') else {}))
        return self._go(client, flow, safe_next(request.args.get('next')))

    def connect(self):
        """Ask Microsoft to let AppTrace use Databricks as the person signed in. Once approved, Entra remembers it."""
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            return redirect('/audit')
        client = self._client(self.settings)
        flow = client.initiate_auth_code_flow(DATABRICKS_SCOPES, redirect_uri=self.settings.url + CALLBACK, login_hint=self.person().email)
        return self._go(client, flow, None, self._session())

    def _go(self, client, flow, target, connecting=None):
        """Send the browser to Microsoft. connecting: the session that connects Databricks, None for a sign-in."""
        if 'auth_uri' not in flow:
            return self._refuse('Microsoft sign-in could not be reached. Try again in a few minutes.', 502)
        value = secrets.token_urlsafe(32)
        with self._lock:
            while len(self._flows) >= MAX_FLOWS:
                del self._flows[next(iter(self._flows))]
            self._flows[self._key(value)] = (time.time(), client, flow, target, connecting)
        return self._set_cookie(redirect(flow['auth_uri']), self.flow_cookie, value, FLOW_MINUTES * 60)

    def callback(self):
        self.prune()
        with self._lock:  # taken out, so a sign-in answer works once and only in the browser that asked for it
            found = self._flows.pop(self._key(request.cookies.get(self.flow_cookie)), None)
        if not found:
            return self._refuse('This sign-in took too long or was already used. Sign in again.', 400)
        _, client, flow, target, connecting = found
        if connecting:
            return self._set_cookie(self._connected(client, flow, connecting), self.flow_cookie, '', 0)
        try:
            result = client.acquire_token_by_auth_code_flow(flow, request.args.to_dict())
        except ValueError:  # the answer doesn't belong to this request
            return self._refuse('This sign-in did not match the one you started. Sign in again.', 400)
        except AzureError as e:
            return self._refuse(str(e), 502)
        if 'access_token' not in result:
            code = re.search(r'AADSTS\d+', str(result.get('error_description') or ''))
            code = code.group() if code else 'no code'
            self._log(f'refused by Entra ({code})')
            return self._refuse({'AADSTS50105': "Your account isn't on the list of people who can use AppTrace. Ask the person who runs it.",
                                 'AADSTS65001': "AppTrace hasn't been approved in your organization yet. Ask the person who runs it.",
                                 'AADSTS65004': 'You declined the permission AppTrace needs to read Azure as you.'}
                                .get(code, f'Microsoft did not complete the sign-in ({code}).'), 403)
        claims = result.get('id_token_claims') or {}
        try:
            person = Person(claims.get('tid'), claims.get('oid'), claims.get('name'), claims.get('preferred_username'))
        except ValueError:
            person = None
        if not person or person.tenant != self.settings.tenant or REQUIRED_ROLE not in (claims.get('roles') or []):
            self._drop(client)
            self._log('refused: no role here', person)
            return self._refuse("Your account isn't on the list of people who can use AppTrace. Ask the person who runs it.", 403)
        accounts = client.get_accounts()
        if len(accounts) != 1:
            self._drop(client)
            return self._refuse('Microsoft did not complete the sign-in. Try again.', 502)
        session = Session(person)
        session.tokens = UserTokens(client, accounts[0], session.touch)
        value = secrets.token_urlsafe(32)  # always a new ID, so one planted before signing in is worthless
        self._end()
        with self._lock:
            self._sessions[self._key(value)] = session
        self._log('signed in', person)
        response = self._set_cookie(redirect(target), self.cookie, value, SESSION_HOURS * 3600)
        return self._set_cookie(response, self.flow_cookie, '', 0)

    def _connected(self, client, flow, session):
        """Microsoft's answer to connect(). It must be for the same person, in the same session. The token that comes with
        it is dropped: the session's own sign-in can get one from now on."""
        def page(text, status=400, title='Databricks not connected'):
            return self._response(message_page(title, html.escape(text), [('Back to New audit', '/audit')]), status)
        if self._session() is not session:
            return page('Your sign-in ended in the meantime. Sign in and connect again.')
        try:
            result = client.acquire_token_by_auth_code_flow(flow, request.args.to_dict())
        except ValueError:
            return page('The answer did not match the one you started. Connect again.')
        except AzureError as e:
            return page(str(e), 502)
        claims = result.get('id_token_claims') or {}
        self._drop(client)
        if 'access_token' not in result:
            code = re.search(r'AADSTS\d+', str(result.get('error_description') or ''))
            code = code.group() if code else 'no code'
            self._log(f'Databricks refused by Entra ({code})', session.person)
            needs_admin = 'Your organization wants an admin to approve this. Ask the person who runs AppTrace.'
            return page({'AADSTS65004': 'You did not approve it. Nothing was changed.', 'AADSTS90094': needs_admin, 'AADSTS90095': needs_admin,
                         'AADSTS65001': needs_admin, 'AADSTS650052': 'Your organization does not use Azure Databricks.',
                         'AADSTS500011': 'Your organization does not use Azure Databricks.'}
                        .get(code, f'Microsoft did not complete it ({code}).'), 403)
        if (claims.get('tid'), claims.get('oid')) != session.person.key:
            return page('You picked another account. Connect again with the one you are signed in with.', 403)
        try:
            session.tokens.token(DATABRICKS_RESOURCE)
        except AzureError:
            return page('Microsoft approved it, but gave no access yet. Sign out of AppTrace, sign in and connect again.', 502)
        self.on_connected(session.person)
        self._log('connected Databricks', session.person)
        return page('The next audit looks inside every workspace you can open. You can close this tab.', 200, 'Databricks connected')

    def sign_out(self):
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':  # a link on another website shouldn't sign people out
            return redirect('/')
        self._end()
        return self._set_cookie(redirect('/signed-out'), self.cookie, '', 0)

    def signed_out(self):
        microsoft = f'https://login.microsoftonline.com/{self.settings.tenant}/oauth2/v2.0/logout'
        return message_page('Signed out', 'AppTrace no longer has access to Azure as you. Your reports stay until they expire, '
                            'and only you can open them.', [('Sign in again', '/signin'), ('Use another account', '/signin?switch=1'),
                                                            ('Sign out of Microsoft too', microsoft)])

    def _end(self):
        """End the session this browser has, if any. An audit it started stops at its next call to Azure."""
        with self._lock:
            session = self._sessions.pop(self._key(request.cookies.get(self.cookie)), None)
        if session:
            session.tokens.forget()

    @staticmethod
    def _drop(client):
        for account in client.get_accounts():
            client.remove_account(account)

    def _refuse(self, text, status):
        page = message_page('Not signed in', html.escape(text), [('Try again', '/signin'), ('Use another account', '/signin?switch=1')])
        return self._set_cookie(self._response(page, status), self.flow_cookie, '', 0)

    @staticmethod
    def _response(page, status):
        from flask import make_response
        return make_response(page, status)

    @staticmethod
    def _log(what, person=None):
        """Who signed in, by ID only: names and email addresses stay out of the log."""
        print(f'sign-in: {what}' + (f' user={person.id}' if person else ''), file=sys.stderr, flush=True)
