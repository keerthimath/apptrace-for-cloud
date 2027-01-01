"""Hosted mode: AppTrace for many people, each seeing only what their own Azure access allows.

This is a separate, smaller server than web_server.py, so what only makes sense on one person's computer (passwords,
viewer shares, config.json, `az login`, repository and Confluence scans) doesn't exist here at all.

Every route works from the person who is signed in. No route takes a person, a folder or an audit name: a request can
only pick among that person's own subscriptions and reports.

create_app() needs an `auth` object, which supplies the sign-in:
  auth.person()      the signed-in hosted_store.Person of this request, or None
  auth.tokens()      their Azure tokens: .token(resource) -> str, raising AzureError once they're signed out
  auth.register(app) adds the sign-in routes; auth.open_paths lists those that work before signing in
"""

import html
import json
import re
import threading
import time
from datetime import datetime, timezone

from flask import Flask, Response, abort, g, jsonify, redirect, request, send_from_directory

import app_tags
import collect_details
import collect_inventory
import graph_export
import offline_copy
from azure_client import AzureClient, AzureError
from dashboard_ui import ROOT, app_configured
from hosted_jobs import Busy, JobTokens
from hosted_page import home_page, readme_page
from hosted_store import GUID
from web_data import APP_GENERATOR, ALL_GENERATOR, DATA_FILES

WEB_DIST = ROOT / 'web' / 'dist'
VIEW_COOKIE = 'apptrace-view'  # the subscription being viewed; only ever used to pick among the person's own reports
SWEEP_MINUTES = 10


def clean_application(data):
    """The application part of a person's settings. Anything else in the request is ignored."""
    data = data if isinstance(data, dict) else {}
    text = lambda v: re.sub(r'\s+', ' ', str(v or '')).strip()[:100]
    words = data.get('keywords') if isinstance(data.get('keywords'), list) else []
    return {'displayName': text(data.get('displayName')), 'select': app_tags.normalize_selection(data.get('select')),
            'keywords': [w for w in dict.fromkeys(text(w) for w in words[:20]) if len(w) >= 3]}


def settings_for(report):
    return {'organization': {}, 'subscription': {'name': report.subscription, 'displayName': report.subscription},
            'application': report.meta.get('application') or {}}


def sees_whole_subscription(client):
    """True when the person can read everything in the subscription, False when Azure doesn't confirm it."""
    try:
        granted = client.list(f'/subscriptions/{client.subscription_id}/providers/Microsoft.Authorization/permissions', '2022-04-01')
    except AzureError:
        return False
    return any({'*', '*/read'} & set(p.get('actions') or [])
               and not any(str(a).lower() in ('*', '*/read') for a in p.get('notActions') or []) for p in granted)


def write_report(store, report):
    """The report's pages and exports, each page saying whose access it was made with and until when it's kept."""
    config, iso = settings_for(report), lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds')
    ALL_GENERATOR.write_dashboard_data(report.path, config)
    if app_configured(config):
        APP_GENERATOR.write_app_files(report.path, config)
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


def run_audit(store, person, job, tokens, subscription, application, app_settings, opener=None):
    """One audit with one person's access. Either a finished report comes out of it, or nothing stays behind."""
    client = AzureClient(JobTokens(tokens, job), subscription['id'], opener, sleep=job.sleep, app_settings=app_settings)
    job.progress('Resources and roles')
    report = store.create(person, subscription['id'], subscription['name'], application=application,
                          appSettings=app_settings, wholeSubscription=sees_whole_subscription(client))
    try:
        log = collect_inventory.Log(report.path, echo=False)
        log(f"Subscription: {subscription['id']}")  # audits are compared by this line, and names can repeat
        resources = collect_inventory.collect(client, report.path, log)
        collect_details.collect_all(client, report.path, resources, progress=job.progress)
        job.progress('Building the report')
        write_report(store, report)
        job.check()
        store.finish(person, report)
    except BaseException:
        store.discard(report)
        raise


def create_app(store, queue, auth, opener=None, sweep=True):
    collect_details.QUIET = True
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=256 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax')
    auth.register(app)
    store.sweep(starting=True)
    rebuild = threading.Lock()
    error = lambda message, status: (jsonify({'status': 'error', 'message': message}), status)

    if sweep:
        def sweeper():
            while True:
                time.sleep(SWEEP_MINUTES * 60)
                store.sweep()
                queue.forget_old()
        threading.Thread(target=sweeper, daemon=True, name='sweep').start()

    @app.before_request
    def require_sign_in():
        if request.path == '/healthz' or request.path in auth.open_paths:
            return None
        g.person = auth.person()
        if g.person is None:
            return error('Sign in first.', 401) if request.path.startswith('/api/') else redirect('/signin')
        # Another website can't send this header or a JSON body, so it can't act for someone who is signed in.
        if request.method not in ('GET', 'HEAD') and (request.headers.get('X-AppTrace') != '1' or not request.is_json):
            return error('This request did not come from AppTrace.', 403)
        return None

    @app.after_request
    def headers(response):
        response.headers.update({'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                                 'Referrer-Policy': 'same-origin'})
        if not request.path.startswith('/ui/assets/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def labels(reports):
        """{label: report}: the subscription's name, with its ID when the person has two of the same name."""
        names = [r.subscription for r in reports.values()]
        return {(r.subscription if names.count(r.subscription) == 1 else f'{r.subscription} ({sid})'): r
                for sid, r in sorted(reports.items(), key=lambda kv: kv[1].subscription.lower())}

    def current():
        """The report being viewed: of the subscription picked, else the newest. None when there is none."""
        reports = store.reports(g.person)
        picked = reports.get(request.cookies.get(VIEW_COOKIE) or '')
        return picked or max(reports.values(), key=lambda r: r.created, default=None)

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
        return home_page(g.person)

    @app.get('/readme')
    def readme():
        return readme_page(store.seconds // 3600)

    @app.get('/ui/')
    @app.get('/ui/<path:path>')
    def web_ui(path=''):
        if path.startswith('assets/'):
            return send_from_directory(WEB_DIST, path)
        return send_from_directory(WEB_DIST, 'index.html', max_age=0)

    @app.get('/view')
    def view():
        target = request.args.get('next', '/')
        response = redirect(target if re.fullmatch(r'/(ui/(all|app|map))?', target) else '/')
        report = labels(store.reports(g.person)).get(request.args.get('subscription', ''))
        if report:
            response.set_cookie(VIEW_COOKIE, report.subscription_id, samesite='Lax', httponly=True, secure=request.is_secure)
        return response

    # ---- reading the person's own reports

    @app.get('/api/me')
    def me():
        words = re.findall(r'[^\W\d_]+', g.person.name or g.person.email.split('@')[0]) or ['?']
        initials = (words[0][0] + (words[-1][0] if len(words) > 1 else '')).upper()
        return jsonify({'name': g.person.name, 'email': g.person.email, 'initials': initials, 'role': 'person'})

    @app.get('/api/audits')
    def audits():
        report, reports = current(), labels(store.reports(g.person))
        when = lambda r: datetime.fromtimestamp(r.created, timezone.utc).strftime('%-d %b %H:%M UTC')
        return jsonify({'current': next((n for n, r in reports.items() if report and r.path == report.path), None),
                        'audits': [{'subscription': n, 'when': when(r)} for n, r in reports.items()]})

    @app.get('/api/data/<kind>')
    def data(kind):
        report = current()
        path = report and kind in DATA_FILES and report.path / DATA_FILES[kind]
        if not path or not path.exists():
            return jsonify({'error': 'not found'}), 404
        return jsonify({**json.loads(path.read_text()), 'viewer': {'role': 'person', 'exports': True}})

    @app.get('/api/graph/<name>')
    def graph(name):
        report = current()
        if name not in graph_export.EXPORT_FILES or not report or not (report.path / name).exists():
            abort(404)
        return send_from_directory(report.path, name, mimetype=graph_export.EXPORT_FILES[name], as_attachment=True)

    @app.get('/api/offline-copy')
    def offline():
        report = current()
        if not report:
            abort(404)
        try:
            page, name = offline_copy.build(report.path)
        except offline_copy.NotBuilt as e:
            return Response(html.escape(str(e)), status=503, mimetype='text/plain')
        return Response(page, mimetype='text/html', headers={'Content-Disposition': f'attachment; filename="{name}"'})

    # ---- making and deleting them

    @app.get('/api/subscriptions')
    def list_subscriptions():
        try:
            return jsonify({'subscriptions': subscriptions()})
        except AzureError as e:
            return error(str(e), 502)

    @app.get('/api/state')
    def state():
        """What the home page shows: the audit in progress, and the report being viewed with its tags to pick an app from."""
        report, out = current(), {'audit': queue.status(g.person), 'report': None}
        if report:
            load = lambda rel: json.loads((report.path / rel).read_text())
            resources = load('01-overview/all-resources.json')
            index = app_tags.TagIndex(resources, load('01-overview/resource-groups.json'), app_tags.tag_keys(settings_for(report)))
            catalog = app_tags.catalog(index, [r['id'] for r in resources if r.get('id')])
            out['report'] = {
                'subscription': report.subscription, 'subscriptionId': report.subscription_id, 'resources': len(resources),
                'created': report.created, 'expires': store.expires(report), 'appSettings': bool(report.meta.get('appSettings')),
                'wholeSubscription': bool(report.meta.get('wholeSubscription')),
                'application': report.meta.get('application') or {}, 'hasApp': (report.path / DATA_FILES['app']).exists(),
                'projects': catalog['projects'], 'applications': catalog['applications']}
        return jsonify(out)

    @app.post('/api/audit')
    def start_audit():
        """Audit a subscription with the person's own access."""
        wanted = str(body().get('subscriptionId') or '').lower()
        if not GUID.fullmatch(wanted):
            return error('Choose a subscription.', 400)
        try:
            subscription = next((s for s in subscriptions() if s['id'] == wanted), None)
        except AzureError as e:
            return error(str(e), 502)
        if not subscription:
            return error('You have no access to that subscription.', 404)
        last = store.reports(g.person).get(wanted)  # keep the application they picked last time
        application = (last.meta.get('application') if last else None) or {}
        person, tokens, app_settings = g.person, auth.tokens(), body().get('appSettings') is True
        try:
            queue.submit(person, lambda job: run_audit(store, person, job, tokens, subscription, application, app_settings, opener))
        except Busy as e:
            return error(str(e), 409)
        response = jsonify({'status': 'success'})
        response.set_cookie(VIEW_COOKIE, wanted, samesite='Lax', httponly=True, secure=request.is_secure)
        return response

    @app.post('/api/audit/stop')
    def stop_audit():
        queue.stop(g.person)
        return jsonify({'status': 'success'})

    @app.post('/api/application')
    def choose_application():
        """Pick the application in the report being viewed. Uses what the audit already collected; nothing is re-read."""
        report = current()
        if not report:
            return error('Run an audit first.', 404)
        report = report._replace(meta={**report.meta, 'application': clean_application(body())})
        try:
            with rebuild:
                store.update(report)
                write_report(store, report)
        except FileNotFoundError:  # deleted or expired in the meantime
            return error('That report is gone. Run a new audit.', 404)
        return jsonify({'status': 'success', 'hasApp': (report.path / DATA_FILES['app']).exists()})

    @app.post('/api/reports/delete')
    def delete_reports():
        store.delete_all(g.person)
        return jsonify({'status': 'success'})

    return app
