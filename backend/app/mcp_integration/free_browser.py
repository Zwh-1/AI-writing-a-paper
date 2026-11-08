"""Fixed free browser scenarios in an isolated Chromium context."""
import json
import subprocess
from .. import security, resource_refs
from ..config import ROOT
from .contracts import fail
from .free_sources import attachment


def capture(pid, identity, args, config):
    node = ROOT/'.runtime/browser/node.exe'
    if not node.is_file(): fail('BROWSER_NOT_INSTALLED', '请安装随项目提供的免费截图浏览器组件', 409)
    request = {'allowed_origins': config.get('allowed_origins', []), 'allow_private': config.get('allow_private', False)}
    if identity in ('M37', 'M03'):
        scenario = config.get('scenarios', {}).get(args.get('scenario_id')) if identity == 'M37' else {'url': args.get('url') or config.get('url')}
        if not scenario: fail('SCENARIO_NOT_APPROVED', '场景须先在本机提供方设置中登记', 403)
        from .policy import origin, check_url
        url = scenario.get('url', args['approved_origin'])
        if origin(url) != args['approved_origin']: fail('SCOPE_DENIED', '场景与批准来源不匹配', 403)
        check_url(url, request)
        request.update(url=url, actions=scenario.get('actions', []), checks=args.get('expected_checks', []), include_html=identity == 'M03')
    else:
        from ..research_records import get
        ref = args.get('webpage_ref', {})
        resource_refs.validate(pid, [ref], remote=True)
        page = get(pid, ref['id'], 'webpage')
        request.update(html=page['data']['html'], checks=args.get('checks', []), actions=[])
    result = subprocess.run([str(node), str(ROOT/'scripts/mcp-browser-provider.cjs')], input=json.dumps(request), capture_output=True,
        text=True, encoding='utf-8', timeout=60, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode: fail('BROWSER_CHECK_FAILED', '浏览器场景未通过；没有生成成功回执', 409)
    value = json.loads(result.stdout)
    shot = {'name': 'browser.png', 'content_base64': value.pop('screenshot'), 'mime_type': 'image/png'}
    if identity == 'M03':
        return {'files': [attachment('snapshot.html', value['html'].encode()), shot], 'url': request['url'], 'captured_at': value['captured_at'],
                'locator': {'kind': 'rendered_dom', 'dynamic_dom': True, 'isolated_session': True}}
    if identity == 'M37': return {'steps': value['steps'], 'url': request['url'], 'captured_at': value['captured_at'], 'checks': value['checks'], 'files': [shot]}
    return {'files': [], 'manifest': {'page_ref': args['webpage_ref'], 'network_scope': request['allowed_origins'], 'verified_at': value['captured_at']}, 'checks': value['checks'], 'screenshots': [shot]}
