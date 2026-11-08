"""Optional Ollama-compatible local inference; no commercial fallback."""
import json
from urllib.parse import urlsplit
from .contracts import canonical, fail, validate_arguments
from .adapters import CONTRACTS

SUPPORTED = {'M19', 'M20', 'M22', 'M23', 'M24'}


def execute(pid, identity, args, config):
    settings = config.get('local_model', {})
    url = settings.get('url', 'http://127.0.0.1:11434'); model = settings.get('model')
    parts = urlsplit(url)
    if parts.hostname not in ('127.0.0.1', 'localhost', '::1') or parts.scheme not in ('http', 'https') or parts.username:
        fail('LOCAL_MODEL_REQUIRED', '免费生成只连接明确配置的本机模型服务', 403)
    if identity not in SUPPORTED or not isinstance(model, str) or not 1 <= len(model) <= 120:
        fail('LOCAL_MODEL_REQUIRED', '请配置已安装的免费本地模型名称', 409)
    from .free_research import execute as materialize
    context = materialize(pid, identity, args, {**config, 'local_model': None}) if identity != 'M23' else {'instruction': 'Only return an exact, versioned edit proposal. Never adopt it.'}
    prompt = ('你是本地论文研究助手。只按给定数据与输入生成候选，缺依据时明确缺口。不得声称完成外部检索、查重或实验，不得伪造引用。输出严格符合JSON Schema的JSON对象。\n'
              + canonical({'business_id': identity, 'arguments': args, 'actual_context': context, 'output_schema': CONTRACTS[identity]['output_schema']}))
    if len(prompt.encode()) > 64000: fail('LOCAL_MODEL_INPUT_LIMIT', '本次本地生成输入超过64KiB，请缩小来源范围')
    from .free_sources import fetch
    origin = parts.scheme + '://' + parts.netloc
    raw, _ = fetch(url.rstrip('/') + '/api/generate', {'allowed_origins': [origin], 'allow_private': True}, method='POST',
                   headers={'Content-Type': 'application/json'}, content=json.dumps({'model': model, 'prompt': prompt, 'stream': False,
                       'format': CONTRACTS[identity]['output_schema'], 'options': {'num_predict': min(settings.get('max_tokens', 2048), 8192)}}).encode())
    response = json.loads(raw)
    try: result = json.loads(response['response'])
    except (ValueError, KeyError, TypeError): fail('LOCAL_MODEL_RESULT_INVALID', '本地模型未返回有效JSON候选', 409)
    validate_arguments(CONTRACTS[identity]['output_schema'], result)
    result['local_model_receipt'] = {'provider': 'local-ollama', 'model': model, 'paid_calls': 0, 'candidate_only': True,
                                     'input_tokens': response.get('prompt_eval_count'), 'output_tokens': response.get('eval_count')}
    return result
