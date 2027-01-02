"""Hosted mode: AppTrace for many people, each seeing only what their own Azure access allows.

This is a separate server from web_server.py, so what only makes sense on one person's computer (passwords, config.json,
`az login`, folders with code) doesn't exist here at all. The settings form and the dashboards are the same.

Every route works from the person who is signed in. No route takes a person or a folder: a request can only pick among the
subscriptions that person can read, their own reports, and the reports someone shared with them.

create_app() needs an `auth` object, which supplies the sign-in:
  auth.person()      the signed-in hosted_store.Person of this request, or None
  auth.tokens()      their Azure tokens: .token(resource) -> str, raising AzureError once they're signed out
  auth.register(app) adds the sign-in routes; auth.open_paths lists those that work before signing in
"""

import base64
import contextlib
import hashlib
import html
import json
import os
import re
import sys
import threading
import time
import traceback
from collections import namedtuple
from datetime import datetime, timezone

from flask import Flask, Response, abort, g, jsonify, redirect, request, send_from_directory

import app_links
import app_tags
import collect_details
import collect_inventory
import confluence
import graph_export
import hosted_scan
import offline_copy
import settings_form
from azure_client import AzureClient, AzureError
from dashboard_ui import ROOT, app_configured, names
from hosted_jobs import Busy, JobTokens
from hosted_page import SCRIPTS, audit_page, invite_page, readme_page, reports_page, share_page, view_application
from hosted_store import GUID, Person
from web_data import APP_GENERATOR, ALL_GENERATOR, DATA_FILES

WEB_DIST = ROOT / 'web' / 'dist'
VIEW_COOKIE = 'apptrace-view'  # the report being viewed; only ever used to pick among those this person may open
SWEEP_MINUTES = 10
WEB_PAGES = r'/(ui/(all|app|map))?'


# Pages run AppTrace's own scripts only, load nothing else from outside but Google's fonts, and talk to this server only.
_hash = lambda script: "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"
CONTENT_POLICY = '; '.join([
    "default-src 'none'", f"script-src 'self' {' '.join(map(_hash, SCRIPTS))}",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com", "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data: blob:", "connect-src 'self'", "form-action 'self'", "base-uri 'none'", "frame-ancestors 'none'"])

# A report as the pages list it. owner: who shared it, or None for the person's own.
View = namedtuple('View', 'id report owner config name application resources created expires stats whole app_settings')
FORM_PARTS = ('displayName', 'select', 'tagKeys', 'keywords', 'repositories', 'confluence')


def clean_settings(data, subscription):
    """The settings form's answer, tidied. Only known fields are kept. Raises ValueError with a message for the person."""
    part = lambda name: data.get(name) if isinstance(data.get(name), dict) else {}
    text = lambda v: re.sub(r'\s+', ' ', str(v or '')).strip()[:100]
    app = {k: v for k, v in part('application').items() if k in FORM_PARTS}
    hosted_scan.use_web_addresses(app)
    try:
        settings_form.clean_application(app)
    except (TypeError, AttributeError):
        raise ValueError('The settings could not be read. Reload the page and try again.') from None
    words = app.get('keywords') if isinstance(app.get('keywords'), list) else []
    app.update(displayName=text(app.get('displayName')), keywords=[w for w in dict.fromkeys(text(w) for w in words[:20]) if w])
    hosted_scan.check_settings(app)
    return {'organization': {'displayName': text(part('organization').get('displayName'))},
            'subscription': {**subscription, 'displayName': text(part('subscription').get('displayName'))}, 'application': app}


def settings_for(report):
    return report.meta.get('settings') or {'organization': {}, 'subscription': {'id': report.subscription_id, 'name': report.subscription},
                                           'application': {}}


def sees_whole_subscription(client):
    """True when the person can read everything in the subscription, False when Azure doesn't confirm it."""
    try:
        granted = client.list(f'/subscriptions/{client.subscription_id}/providers/Microsoft.Authorization/permissions', '2022-04-01')
    except AzureError:
        return False
    return any({'*', '*/read'} & set(p.get('actions') or [])
               and not any(str(a).lower() in ('*', '*/read') for a in p.get('notActions') or []) for p in granted)


def write_report(store, report):
    """The report's pages and exports, each page saying whose access it was made with and until when it's kept.
    Returns the headline numbers."""
    config, iso = settings_for(report), lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds')
    resources = ALL_GENERATOR.write_dashboard_data(report.path, config)
    stats = {'all': settings_form.dashboard_stats(resources)}
    if app_configured(config):
        stats['app'] = settings_form.dashboard_stats(APP_GENERATOR.write_app_files(report.path, config))
    else:
        APP_GENERATOR.remove_app_files(report.path)
    access = {'by': report.meta['by'], 'made': iso(report.created), 'expires': iso(store.expires(report)),
              'wholeSubscription': bool(report.meta.get('wholeSubscription')), 'appSettings': bool(report.meta.get('appSettings'))}
    for name in DATA_FILES.values():
        path = report.path / name
        if path.exists():
            page = json.loads(path.read_text())
            page['audit']['auditedAt'] = access['made']  # with its time zone, so the browser shows local time
            if (page.get('changes') or {}).get('previousTime'):
                page['changes']['previousTime'] += '+00:00'  # folder names are in UTC here
            path.write_text(json.dumps({**page, 'access': access}, ensure_ascii=False))
    return stats


def run_audit(store, person, job, tokens, config, app_settings, repo_tokens=None, wiki_token=None, hosts=(), opener=None, databricks=False):
    """One audit with one person's access. Either a finished report comes out of it, or nothing stays behind."""
    subscription, application = config['subscription'], config['application']
    job_tokens = JobTokens(tokens, job, databricks)
    client = AzureClient(job_tokens, subscription['id'], opener, sleep=job.sleep, app_settings=app_settings)
    job.progress('Resources and roles')
    report = store.create(person, subscription['id'], subscription['name'], settings=config,
                          appSettings=app_settings, wholeSubscription=sees_whole_subscription(client))
    try:
        log = collect_inventory.Log(report.path, echo=False)
        log(f"Subscription: {subscription['id']}")  # audits are compared by this line, and names can repeat
        resources = collect_inventory.collect(client, report.path, log)
        collect_details.collect_all(client, report.path, resources, progress=job.progress, open=hosted_scan.checked_open(job=job))
        if application.get('repositories'):
            job.progress('Code repositories')
            hosted_scan.Repositories(job_tokens, repo_tokens, hosts, job).scan(report.path, config)
        if application.get('confluence'):
            job.progress('Confluence pages')
            hosted_scan.scan_wiki(report.path, config, wiki_token, hosts, job)
        job.progress('Building the report')
        stats = write_report(store, report)
        job.check()
        store.finish(person, report, stats=stats, resources=dict(stats['all'])['Resources'])
    except BaseException:
        store.discard(report)
        raise


def create_app(store, queue, auth, people, shares, secrets, opener=None, sweep=True, url=None, sleeps=False, hosts=()):
    """url: this server's own address. Requests that used another one are refused, and https turns on secure cookies.
    sleeps: it stops when nobody uses it; the pages then say so. hosts: private addresses that repositories and wikis may have."""
    collect_details.QUIET = True
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=256 * 1024)
    auth.on_connected = lambda person: people.change(person, databricks=True)
    testing = set()  # people whose connection test is running: one each, so nobody can take all of the server's threads

    def log_exception(info):
        """Where a request failed, not the message: it may name someone's resources."""
        at = info[2] and traceback.extract_tb(info[2])[-1]
        print(f'Request failed: {info[0].__name__} at {at.filename.rsplit("/", 1)[-1]}:{at.lineno}' if at else 'Request failed', file=sys.stderr)
    app.log_exception = log_exception
    https, host = bool(url and url.startswith('https:')), url and url.split('://', 1)[1].lower()
    auth.register(app)
    store.sweep(starting=True)
    error = lambda message, status: (jsonify({'status': 'error', 'message': message}), status)

    if sweep:
        def sweeper():
            while True:
                time.sleep(SWEEP_MINUTES * 60)
                store.sweep()
                people.forget_unused(secrets)
                queue.forget_old()
                getattr(auth, 'prune', lambda: None)()
        threading.Thread(target=sweeper, daemon=True, name='sweep').start()

    @app.before_request
    def require_sign_in():
        if request.path == '/healthz':
            return None
        if host and request.host.lower() != host:
            return error('Wrong address.', 400)
        if request.path in auth.open_paths:
            return None
        g.person = auth.person()
        if g.person is None:
            return error('Sign in first.', 401) if request.path.startswith('/api/') else redirect('/signin?next=' + request.path)
        # Another website can't send this header or a JSON body, so it can't act for someone who is signed in.
        if request.method not in ('GET', 'HEAD') and (request.headers.get('X-AppTrace') != '1' or not request.is_json):
            return error('This request did not come from AppTrace.', 403)
        return None

    @app.after_request
    def headers(response):
        response.headers.update({'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                                 'Referrer-Policy': 'same-origin', 'Cross-Origin-Opener-Policy': 'same-origin'})
        if not request.path.startswith('/api/offline-copy'):  # a download, which carries its own scripts
            response.headers['Content-Security-Policy'] = CONTENT_POLICY
        if https:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        if not request.path.startswith('/ui/assets/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def view_of(report, share=None):
        config, stats = settings_for(report), report.meta.get('stats') or {}
        return View((share['id'] + '.' if share else '') + report.path.name, report, share and (share['owner']['name'] or share['owner']['email']),
                    config, names(config)['subscription'], view_application(config), report.meta.get('resources') or 0, report.created,
                    store.expires(report), stats, bool(report.meta.get('wholeSubscription')), bool(report.meta.get('appSettings')))

    def views():
        """Every report this person may open, newest first: their own, and those of subscriptions shared with them."""
        if 'views' not in g:
            found = [view_of(r) for r in store.reports(g.person)]
            for share in shares.with_(g.person):
                owner = Person(share['owner']['tenant'], share['owner']['id'])
                found += [view_of(r, share) for r in store.reports(owner) if r.subscription_id == share['subscriptionId']]
            g.views = sorted(found, key=lambda v: v.created, reverse=True)
        return g.views

    def current():
        """The report being viewed: the one picked, else their own newest, else the newest shared one. None without any."""
        picked = next((v for v in views() if v.id == request.cookies.get(VIEW_COOKIE)), None)
        return picked or next((v for v in views() if not v.owner), None) or next(iter(views()), None)

    def own_report():
        """The report being viewed, for downloads: only the person's own."""
        view = current()
        if not view or view.owner:
            abort(404)
        return view.report

    def saved():
        """What this person last saved: {'config', 'appSettings', 'databricks' (connected), 'secrets'}."""
        return {'config': {}, 'appSettings': False, 'databricks': False, 'secrets': {}, **people.get(g.person)}

    wiki_host = lambda config: (((config.get('application') or {}).get('confluence') or {}).get('url') or '')[8:].split('/')[0].lower()

    def secret(kind, where=''):
        name = (saved()['secrets'].get(kind) or {}).get(where)
        return secrets.get(name) if name else None

    def keep_secret(kind, where, value):
        """Keep a token (None: forget it). kind: 'repositories' or 'confluence'; where: the wiki's host."""
        with people.lock:
            mine = saved()['secrets']
            old, new = (mine.get(kind) or {}).get(where), secrets.put(value) if value else None
            kept = {k: v for k, v in (mine.get(kind) or {}).items() if k != where}
            people.change(g.person, secrets={**mine, kind: {**kept, where: new} if new else kept})
        if old:
            secrets.delete(old)

    def one_token(value):
        token = str(value or '').strip()
        if len(token) > 4096 or re.search(r'\s', token):
            raise ValueError('Paste the token on its own, without spaces.')
        return token

    def typed_token(name):
        return one_token(body().get(name))

    def typed_repo_tokens(name, repositories):
        """{host: token} from the form, for the hosts of these repositories only."""
        typed = body().get(name) if isinstance(body().get(name), dict) else {}
        found = {key: one_token(typed.get(key)) for key in {hosted_scan.token_key(r['url']) for r in repositories}}
        return {k: v for k, v in found.items() if v}

    def repo_tokens_for(repositories, typed):
        """The token for each of these repositories' hosts: the one just typed, else the saved one."""
        found = {key: typed.get(key) or secret('repositories', key) for key in {hosted_scan.token_key(r['url']) for r in repositories}}
        return {k: v for k, v in found.items() if v}

    @contextlib.contextmanager
    def one_test():
        if g.person.key in testing:
            raise ValueError('A connection test is already running. Wait until it finishes.')
        testing.add(g.person.key)
        try:
            yield
        finally:
            testing.discard(g.person.key)

    @app.errorhandler(AzureError)
    def azure_error(e):
        return error(str(e), 502) if request.path.startswith('/api/') else (html.escape(str(e)), 502)

    @app.errorhandler(ValueError)
    def value_error(e):
        if type(e) is not ValueError or not request.path.startswith('/api/'):
            raise e
        return error(str(e), 400)

    def subscriptions():
        rows = AzureClient(auth.tokens(), opener=opener).list('/subscriptions', '2022-12-01')
        return sorted(({'id': s['subscriptionId'].lower(), 'name': s.get('displayName') or s['subscriptionId']}
                       for s in rows if s.get('state', 'Enabled') == 'Enabled'), key=lambda s: s['name'].lower())

    # ---- pages

    @app.get('/healthz')
    def healthz():
        return 'ok'

    @app.get('/')
    def home():
        return reports_page(views(), current(), sleeps)

    @app.get('/readme')
    def readme():
        return readme_page(current(), store.seconds // 86400, secrets.place, sleeps)

    @app.get('/audit')
    def new_audit():
        """The settings form, with what this person last saved, or with the settings of the report named by `from`."""
        mine = saved()
        config, read = mine['config'], mine['appSettings']
        source = next((v for v in views() if v.id == request.args.get('from') and not v.owner), None)
        if source:
            config, read = source.config, source.app_settings
        sub = (config.get('subscription') or {}).get('id')
        report = source or next((v for v in views() if not v.owner and v.report.subscription_id == sub), None)
        keys = app_tags.tag_keys(config)
        catalog = {'projects': [], 'applications': [], 'otherKeys': [], 'otherTags': [], 'projectApps': {}, 'suggestions': [], 'keys': keys}
        if report:
            index, tagged = app_links.tag_index(report.report.path, keys)
            catalog = settings_form.tag_catalog(index, [r['id'] for r in tagged], source='audit', subscription=sub)
        return audit_page(current(), config, catalog, report and report.report.path, read_app_settings=read, token_place=secrets.place,
                          repo_tokens=sorted(mine['secrets'].get('repositories') or {}), databricks=mine['databricks'],
                          has_wiki_token=bool((mine['secrets'].get('confluence') or {}).get(wiki_host(config))))

    @app.get('/share')
    def share():
        own = {v.report.subscription_id: v.name for v in reversed(views()) if not v.owner}
        return share_page(current(), own, shares.by(g.person), shares.with_(g.person))

    @app.get('/invite/<token>')
    def invitation(token):
        found = shares.invitation(token)
        return invite_page(found, token, own=bool(found) and (found['owner']['tenant'], found['owner']['id']) == g.person.key)

    @app.get('/ui/')
    @app.get('/ui/<path:path>')
    def web_ui(path=''):
        if path.startswith('assets/'):
            return send_from_directory(WEB_DIST, path)
        if not views():  # an old link or tab, after the reports were deleted
            return redirect('/')
        return send_from_directory(WEB_DIST, 'index.html', max_age=0)

    @app.get('/view')
    def view():
        target = request.args.get('next', '/')
        response = redirect(target if re.fullmatch(WEB_PAGES, target) else '/')
        found = next((v for v in views() if v.id == request.args.get('report')), None)
        if found:
            response.set_cookie(VIEW_COOKIE, found.id, samesite='Lax', httponly=True, secure=https)
        return response

    # ---- reading the person's own reports

    @app.get('/api/me')
    def me():
        words = re.findall(r'[^\W\d_]+', g.person.name or g.person.email.split('@')[0]) or ['?']
        initials = (words[0][0] + (words[-1][0] if len(words) > 1 else '')).upper()
        return jsonify({'name': g.person.name, 'email': g.person.email, 'initials': initials, 'role': 'person'})

    @app.get('/api/audits')
    def audits():
        view = current()
        return jsonify({'current': view and view.id, 'audits': [
            {'id': v.id, 'at': v.created, 'subscription': ' · '.join(x for x in (v.name, v.application, v.owner and f'shared by {v.owner}') if x),
             'when': datetime.fromtimestamp(v.created, timezone.utc).strftime('%-d %b %H:%M UTC')} for v in views()]})

    @app.get('/api/data/<kind>')
    def data(kind):
        view = current()
        path = view and kind in DATA_FILES and view.report.path / DATA_FILES[kind]
        if not path or not path.exists():
            return jsonify({'error': 'not found'}), 404
        return jsonify({**json.loads(path.read_text()), 'viewer': {'role': 'viewer' if view.owner else 'person', 'exports': not view.owner, 'hosted': True}})

    @app.get('/api/graph/<name>')
    def graph(name):
        report = own_report()
        if name not in graph_export.EXPORT_FILES or not (report.path / name).exists():
            abort(404)
        return send_from_directory(report.path, name, mimetype=graph_export.EXPORT_FILES[name], as_attachment=True)

    @app.get('/api/offline-copy')
    def offline():
        try:
            page, name = offline_copy.build(own_report().path)
        except offline_copy.NotBuilt as e:
            return Response(html.escape(str(e)), status=503, mimetype='text/plain')
        return Response(page, mimetype='text/html', headers={'Content-Disposition': f'attachment; filename="{name}"'})

    @app.post('/api/reports/delete')
    def delete_reports():
        """One of the person's own reports, or all of them."""
        wanted, everything = body().get('report'), body().get('all') is True
        for v in views():
            if not v.owner and (everything or v.id == wanted):
                store.discard(v.report)
        return jsonify({'status': 'success'})

    # ---- the settings form

    @app.get('/api/subscriptions')
    def list_subscriptions():
        return jsonify({'subscriptions': subscriptions()})

    def chosen_subscription(value):
        """One of the subscriptions this person can read, by ID."""
        wanted = str(value or '').lower()
        found = next((s for s in subscriptions() if s['id'] == wanted), None) if GUID.fullmatch(wanted) else None
        if not found:
            raise ValueError('Choose a subscription you have access to.')
        return found

    @app.post('/api/tags')
    def subscription_tags():
        """Tag keys and values of a subscription, read live with the person's own access."""
        sub = chosen_subscription(body().get('subscription'))
        keys = settings_form.clean_tag_keys(body().get('tagKeys')) or app_tags.tag_keys({})
        client = AzureClient(auth.tokens(), sub['id'], opener)
        resources = collect_inventory.list_resources(client)
        try:
            groups = client.list(f"/subscriptions/{sub['id']}/resourcegroups", '2021-04-01')
        except AzureError:
            groups = []
        index = app_tags.TagIndex(resources, groups, keys)
        return jsonify(settings_form.tag_catalog(index, [r['id'] for r in resources if r.get('id')], source='live',
                                                 subscription=sub['id'], resources=len(resources)))

    @app.post('/api/repos/test')
    def test_repositories():
        application = {'repositories': body().get('repos') or []}
        hosted_scan.use_web_addresses(application)
        settings_form.clean_application(application)
        hosted_scan.check_settings(application)
        repos = application['repositories']
        with one_test():
            way_in = hosted_scan.Repositories(auth.tokens(), repo_tokens_for(repos, typed_repo_tokens('tokens', repos)), hosts, seconds=90)
            results = [(r, *way_in.check(r)) for r in repos]
        return jsonify({'status': 'success', 'results': [{'repo': r['url'], 'ok': ok, 'detail': detail} for r, ok, detail in results]})

    @app.get('/api/databricks')
    def databricks():
        return jsonify({'connected': saved()['databricks']})

    @app.post('/api/databricks/disconnect')
    def disconnect_databricks():
        people.change(g.person, databricks=False)
        return jsonify({'status': 'success'})

    @app.post('/api/confluence/test')
    def test_confluence():
        application = {'confluence': {'url': body().get('url')}}
        settings_form.clean_application(application)
        hosted_scan.check_settings(application)
        if not application['confluence']:
            raise ValueError('Add the wiki address first.')
        token = typed_token('token') or secret('confluence', wiki_host({'application': application}))
        if not token:
            raise ValueError('Paste a personal access token first.')
        try:
            with one_test():
                return jsonify({'status': 'success', 'user': hosted_scan.wiki(application['confluence']['url'], token, hosts, timeout=20).check()})
        except confluence.ConfluenceError as e:
            raise ValueError(str(e)) from None

    @app.post('/api/tokens/delete')
    def forget_token():
        kind = body().get('kind')
        for where in list((saved()['secrets'].get(kind) or {}) if kind in ('repositories', 'confluence') else {}):
            keep_secret(kind, where, None)
        return jsonify({'status': 'success'})

    @app.post('/api/config')
    def save_and_audit():
        """Save the settings and audit the subscription with the person's own access."""
        data = body()
        config = clean_settings(data, chosen_subscription((data.get('subscription') or {}).get('name') if isinstance(data.get('subscription'), dict) else None))
        repos = config['application'].get('repositories') or []
        typed, wiki_token, where = typed_repo_tokens('repoTokens', repos), typed_token('confluenceToken'), wiki_host(config)
        if wiki_token and not where:
            raise ValueError('Add the Confluence address before the token.')
        if queue.busy(g.person):
            return error('You already have an audit running. Save again when it finishes.', 409)
        app_settings = data.get('appSettings') is True
        people.change(g.person, config=config, appSettings=app_settings, used=people.clock())
        for key, value in typed.items():
            keep_secret('repositories', key, value)
        if wiki_token:
            keep_secret('confluence', where, wiki_token)
        databricks = saved()['databricks']
        person, tokens, repo_tokens = g.person, auth.tokens(), repo_tokens_for(repos, typed)
        wiki_token = (wiki_token or secret('confluence', where)) if where else None
        try:
            queue.submit(person, lambda job: run_audit(store, person, job, tokens, config, app_settings, repo_tokens, wiki_token, hosts, opener, databricks))
        except Busy as e:
            return error(str(e), 409)
        response = jsonify({'status': 'success', 'auditStarted': True})
        response.delete_cookie(VIEW_COOKIE)  # the new report opens when it's done
        return response

    @app.post('/api/config/reset')
    def reset_settings():
        people.change(g.person, config=settings_form.reset(saved()['config']), appSettings=False)
        return jsonify({'status': 'success'})

    @app.get('/api/audit/status')
    def audit_status():
        return jsonify(queue.status(g.person))

    @app.post('/api/audit/stop')
    def stop_audit():
        queue.stop(g.person)
        return jsonify({'status': 'success'})

    # ---- sharing

    @app.post('/api/shares')
    def invite():
        mine = {v.report.subscription_id: v.name for v in reversed(views()) if not v.owner}
        wanted = body().get('subscriptionId')
        if wanted not in mine:
            raise ValueError('Pick a subscription that has a report.')
        return jsonify({'status': 'success', 'token': shares.invite(g.person, wanted, mine[wanted])})

    @app.post('/api/shares/accept')
    def accept():
        if not shares.accept(str(body().get('token') or ''), g.person):
            return error('This invitation can’t be used. Ask for a new one.', 404)
        return jsonify({'status': 'success'})

    @app.post('/api/shares/end')
    def end_share():
        if not shares.end(g.person, body().get('id')):
            return error('That share is already gone.', 404)
        return jsonify({'status': 'success'})

    return app


def main():
    """Start it from environment variables:

      APPTRACE_URL                         its address, e.g. https://apptrace.contoso.example, or http://localhost:8000
      APPTRACE_TENANT_ID                   the Entra tenant whose people can sign in
      APPTRACE_CLIENT_ID                   the app registration
      APPTRACE_MANAGED_IDENTITY_CLIENT_ID  the app's managed identity (not on localhost)
      APPTRACE_STORAGE                     blob container that keeps reports and settings: https://<account>.blob.core.windows.net/<container>
      APPTRACE_VAULT                       Key Vault that keeps people's tokens: https://<name>.vault.azure.net
      APPTRACE_HOSTS                       private hosts that repositories and wikis may have, separated by commas
      APPTRACE_DATA                        folder for working copies (default: data/hosted)
      APPTRACE_SLEEPS                      set it if the host stops the app when nobody uses it
      PORT                                 port to listen on (default: 8000)

    One process only: sign-ins and running audits are in its memory.
    """
    from pathlib import Path
    from hosted_auth import EntraAuth, Settings
    from hosted_azure import BlobFiles, FolderFiles, IdentityTokens, MemorySecrets, VaultSecrets
    from hosted_jobs import AuditQueue
    from hosted_store import PeopleSettings, ReportStore, Shares
    env = os.environ.get
    try:
        settings = Settings(env('APPTRACE_URL'), env('APPTRACE_TENANT_ID'), env('APPTRACE_CLIENT_ID'),
                            env('APPTRACE_MANAGED_IDENTITY_CLIENT_ID'))
        if not settings.local and not (env('APPTRACE_STORAGE') and env('APPTRACE_VAULT')):
            raise ValueError('APPTRACE_STORAGE and APPTRACE_VAULT are needed unless it runs on localhost')
        data, identity = Path(env('APPTRACE_DATA') or ROOT / 'data' / 'hosted'), IdentityTokens(settings.managed_identity)
        files = BlobFiles(env('APPTRACE_STORAGE'), identity) if env('APPTRACE_STORAGE') else FolderFiles(data / 'kept')
        secrets = VaultSecrets(env('APPTRACE_VAULT'), identity) if env('APPTRACE_VAULT') else MemorySecrets()
    except ValueError as e:
        print(f'{e}\n\n{main.__doc__}')
        return 1
    os.umask(0o077)
    hosts = tuple(h.strip().lower() for h in (env('APPTRACE_HOSTS') or '').split(',') if h.strip())
    app = create_app(ReportStore(data / 'work', files), AuditQueue(), EntraAuth(settings), PeopleSettings(files), Shares(files), secrets,
                     url=settings.url, sleeps=bool(env('APPTRACE_SLEEPS')), hosts=hosts)
    port = int(env('PORT') or 8000)
    print(f'AppTrace for teams on {settings.url}', flush=True)
    if settings.local:
        app.run('127.0.0.1', port, threaded=True)
    else:
        import signal
        import waitress
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # how a container is asked to stop
        waitress.serve(app, host='0.0.0.0', port=port, threads=16, ident=None)
    return 0


if __name__ == '__main__':
    sys.exit(main())
