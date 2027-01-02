"""The Ops scripts in infra/scripts, against a stand-in for the Azure CLI that only writes down what it is asked."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'infra/scripts'
SUB = '00000000-0000-0000-0000-000000000000'
ID = '11111111-1111-1111-1111-111111111111'
GROUP = f'/subscriptions/{SUB}/resourceGroups/rg-contoso/providers'
SHARED = f'/subscriptions/{SUB}/resourceGroups/rg-shared/providers'
MINE = {'REGISTRY_ID': f'{SHARED}/Microsoft.ContainerRegistry/registries/crcontoso',
        'ENVIRONMENT_ID': f'{SHARED}/Microsoft.App/managedEnvironments/cae-contoso',
        'STORAGE_ACCOUNT_ID': f'{SHARED}/Microsoft.Storage/storageAccounts/stcontoso',
        'KEY_VAULT_ID': f'{SHARED}/Microsoft.KeyVault/vaults/kv-contoso'}

AZ = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]; line = ' '.join(a); facts = json.loads(os.environ['FACTS'])
open(os.environ['LOG'], 'a').write(json.dumps(a) + '\n')
for words, answer in facts:
    if all(w in line for w in words):
        if answer is None: sys.exit(3)
        print(answer); sys.exit()
if a[:2] == ['resource', 'show']: print(a[a.index('--ids') + 1])
'''


@pytest.fixture
def ops(tmp_path):
    (tmp_path / 'az').write_text(AZ)
    (tmp_path / 'az').chmod(0o755)
    log = tmp_path / 'log'

    def run(script, *args, facts=(), answer='', **settings):
        values = {'SUBSCRIPTION': 'Contoso', 'RESOURCE_GROUP': 'rg-contoso', 'LOCATION': 'East US', 'PEOPLE': ID,
                  'ALLOWED_IPS': '203.0.113.7', **settings}
        (tmp_path / 'settings.env').write_text(''.join(f'{k}="{v}"\n' for k, v in values.items()))
        log.write_text('')
        known = [*facts, (['account show', '--query id'], SUB), (['permissions?api'], '1'), (['registrationState'], 'Registered'),
                 (['containerapp show', 'APPTRACE_CLIENT_ID'], ID), (['identity show'], ID),
                 (['registries/', 'roleAssignmentMode'], 'Succeeded LegacyRegistryPermissions Enabled'),
                 (['managedEnvironments/', 'provisioningState'], 'East US|Succeeded|false'),
                 (['storageAccounts/', '[kind'], 'StorageV2 Enabled Allow'), (['vaults/', 'enableRbac'], 'true Enabled Allow'),
                 (['outputs.storageId'], settings.get('STORAGE_ACCOUNT_ID') or f'{GROUP}/Microsoft.Storage/storageAccounts/stnew'),
                 (['outputs.vaultId'], settings.get('KEY_VAULT_ID') or f'{GROUP}/Microsoft.KeyVault/vaults/kv-new'),
                 (['outputs.url'], 'https://apptrace.invalid')]
        done = subprocess.run(['/bin/bash', str(SCRIPTS / script), *args, '--settings', str(tmp_path / 'settings.env')], text=True,
                              capture_output=True, input=answer, timeout=60,
                              env={**os.environ, 'PATH': f'{tmp_path}:{os.environ["PATH"]}', 'LOG': str(log), 'FACTS': json.dumps(known)})
        done.calls = [json.loads(x) for x in log.read_text().splitlines()]
        done.changes = [' '.join(c) for c in done.calls if re.search(r'\b(create|delete|build|restart|update|post)\b', ' '.join(c[:5]))]
        return done
    return run


def parameters(done):
    call = next(c for c in done.calls if c[:3] == ['deployment', 'group', 'what-if'])
    return dict(x.split('=', 1) for x in call[call.index('-p') + 1:] if '=' in x and not x.startswith('changes'))


def test_a_new_installation_gives_the_template_nothing_to_reuse(ops):
    done = ops('deploy.sh', '--preview', facts=[(['group show', '--query id'], 'yes')])
    assert done.returncode == 0, done.stderr
    p = parameters(done)
    assert not any(p[k] for k in ('environmentId', 'storageAccountId', 'keyVaultId', 'registrationClientId'))
    assert p['registryId'].startswith(f'{GROUP}/Microsoft.ContainerRegistry/registries/crapptrace')
    assert (p['people'], p['allowedIps'], p['location'], p['tags']) == (f'["{ID}"]', '["203.0.113.7/32"]', 'eastus', '{}')
    assert done.changes == []


def test_what_you_have_is_passed_on_and_checked(ops):
    done = ops('deploy.sh', '--preview', facts=[(['group show', '--query id'], 'yes'), (['container-rm'], None)], TAGS='team=platform', **MINE)
    assert done.returncode == 0, done.stdout + done.stderr
    p = parameters(done)
    assert [p[k] for k in ('registryId', 'environmentId', 'storageAccountId', 'keyVaultId')] == list(MINE.values())
    assert p['tags'] == '{"team":"platform"}'
    assert 'read and change every secret in kv-contoso' in done.stdout


def test_the_template_knows_every_parameter(ops):
    done = ops('deploy.sh', '--preview', facts=[(['group show', '--query id'], 'yes')])
    known = set(re.findall(r'^param (\w+)', (ROOT / 'infra/main.bicep').read_text(), re.M))
    assert set(parameters(done)) == known


@pytest.mark.parametrize('facts, problem', [
    ((['vaults/', 'enableRbac'], 'false Enabled Allow'), 'uses access policies'),
    ((['managedEnvironments/', 'provisioningState'], 'West Europe|Succeeded|false'), 'is in westeurope, but LOCATION is eastus'),
    ((['registries/', 'roleAssignmentMode'], 'Succeeded AbacRepositoryPermissions Enabled'), 'AcrPull role does nothing'),
    ((['storageAccounts/', '[kind'], 'FileStorage Enabled Allow'), 'must be StorageV2'),
    ((['permissions?api'], '0'), "can't give roles"),
    ((['containerapp show'], None), 'already has a container apptrace'),
])
def test_existing_things_that_would_not_work_stop_the_deployment(ops, facts, problem):
    done = ops('deploy.sh', '--yes', '--image', 'x', facts=[facts], **MINE)
    assert done.returncode == 1 and problem in done.stdout
    assert done.changes == []


def test_nothing_happens_without_the_word(ops):
    for script, args in (('deploy.sh', ['--image', 'x']), ('remove.sh', []), ('restart.sh', []), ('rollback.sh', ['x']), ('people.sh', ['add', ID])):
        for answer in ('', 'yes\n'):
            done = ops(script, *args, answer=answer)
            assert done.returncode == 0 and 'Nothing was changed.' in done.stdout, (script, done.stdout, done.stderr)
            assert done.changes == [], script


def test_status_asks_the_cli_in_words_it_knows(ops):
    done = ops('status.sh', '--logs', facts=[(['containerapp replica list'], '1'), (['containerapp logs show'], 'a log line')])
    assert done.returncode == 0 and '1 of 1' in done.stdout and 'a log line' in done.stdout, done.stdout + done.stderr


def test_deploy_creates_what_is_missing(ops):
    done = ops('deploy.sh', '--image', 'x', answer='deploy\n', facts=[(['group show'], None), (['resource show'], None)])
    assert [c.split(' --')[0] for c in done.changes] == ['group create', 'acr create', 'deployment group create'], done.stderr


def test_remove_leaves_what_you_had(ops):
    done = ops('remove.sh', answer='remove\n', **MINE)
    assert done.returncode == 0, done.stderr
    gone = [c for c in done.changes if c.startswith('resource delete')]
    assert len(gone) == 2 and f'{GROUP}/Microsoft.App/containerApps/apptrace' in gone[0] and '/id-apptrace' in gone[1]
    assert not any('rg-shared' in c for c in done.changes)
    assert not any(c.startswith('group delete') for c in done.changes)


def test_remove_takes_what_was_created(ops):
    done = ops('remove.sh', answer='remove\n', facts=[(['tags.createdBy'], 'apptrace-deploy'), (['resource list'], '0')])
    text = '\n'.join(done.changes)
    for part in ('containerApps/apptrace', 'cae-apptrace', 'stnew', 'kv-new', 'crapptrace', 'id-apptrace', f'ad app delete --id {ID}', 'group delete'):
        assert part in text, part


def test_remove_keeps_a_group_with_other_things_in_it(ops):
    for facts in ([(['tags.createdBy'], 'apptrace-deploy'), (['resource list'], '3')], [(['tags.createdBy'], ''), (['resource list'], '0')]):
        assert not any(c.startswith('group delete') for c in ops('remove.sh', '--yes', facts=facts).changes)


@pytest.mark.parametrize('name, value', [
    ('ALLOWED_IPS', '0.0.0.0/0'), ('ALLOWED_IPS', ''), ('PEOPLE', ''), ('PEOPLE', 'a\\",\\"b'), ('NAME', 'Bad_Name'), ('CORES', '8'),
    ('KEY_VAULT_ID', 'kv-contoso'), ('KEY_VAULT_ID', MINE['STORAGE_ACCOUNT_ID']), ('ALWAYS_ON', 'maybe'), ('TAGS', 'team'), ('PRIVATE_HOSTS', 'https://x')])
def test_wrong_settings_are_refused(ops, name, value):
    done = ops('deploy.sh', '--yes', '--image', 'x', **{name: value})
    assert done.returncode == 1 and name in done.stderr
    assert done.changes == []


def test_configure_writes_settings_the_other_scripts_accept(ops, tmp_path):
    new = tmp_path / 'new.env'
    facts = json.dumps([(['account show', '--query name'], 'Contoso'), (['account show', '--query id'], SUB),
                        (['resource list', 'vaults'], f"{MINE['KEY_VAULT_ID']}\trg-shared\teastus")])
    answers = '\n'.join(['', 'existing', 'rg-contoso', '', '', '', '', '', '1', '', ID, '203.0.113.7']) + '\n'
    done = subprocess.run(['/bin/bash', str(SCRIPTS / 'configure.sh'), '--settings', str(new)], input=answers, text=True, capture_output=True,
                          env={**os.environ, 'PATH': f'{tmp_path}:{os.environ["PATH"]}', 'LOG': str(tmp_path / 'log'), 'FACTS': facts})
    assert done.returncode == 0, done.stderr
    text = new.read_text()
    assert f'KEY_VAULT_ID="{MINE["KEY_VAULT_ID"]}"' in text and 'STORAGE_ACCOUNT_ID=""' in text and f'PEOPLE="{ID}"' in text
