"""Measure the prepared wire; local tokenizers are explicitly registered and verified."""
import math
from . import db
from .ai_contracts import canonical,digest
from .ai_contracts.request import WireMeasurementV1


def measure(prepared,cfg):
    body=prepared.body;wire=canonical(body)
    # Images retain the existing conservative physical limit plus an explicit reserve.
    def redact_images(value):
        if isinstance(value,str) and value.startswith('data:image/'):return '[image]'
        if isinstance(value,list):return [redact_images(x) for x in value]
        if isinstance(value,dict):return {k:redact_images(v) for k,v in value.items()}
        return value
    text=canonical(redact_images(body));method='legacy_bytes';fingerprint=None;reason='no_verified_tokenizer';margin=512
    estimate=len(text.encode('utf-8'))
    registry=db.setting('tokenizer_registry',{})
    entry=registry.get(digest(prepared.endpoint_identity),{})
    from .optimization import enabled
    if entry and not entry.get('disabled') and enabled('tokens'):
        from .model_install import status
        asset=status(entry.get('asset_model',''))
        if asset['ready'] and asset['fingerprint']==entry.get('asset_fingerprint'):
            try:
                from tokenizers import Tokenizer
                from pathlib import Path
                path=Path(asset['path'])/entry.get('file','tokenizer.json')
                if path.resolve().is_relative_to(Path(asset['path']).resolve()):
                    estimate=len(Tokenizer.from_file(str(path)).encode(text).ids)
                    method='verified_tokenizer_with_margin';fingerprint=asset['fingerprint'];reason=None
                    margin=max(512,math.ceil(estimate*.15))
            except (ImportError,ValueError,OSError):reason='tokenizer_unavailable'
        else:reason='tokenizer_identity_changed'
    image=8192 if prepared.request_kind=='vision' else 0
    return WireMeasurementV1(method=method,tokenizer_fingerprint=fingerprint,wire_hash=prepared.wire_hash,
        text_estimate=estimate,protocol_and_tool_reserve=0,image_reserve=image,safety_margin=margin,
        reserved_output=int(cfg.get('max_output_tokens',8192)),input_budget_value=estimate+image+margin,
        exact=False,fallback_reason=reason)


def check(prepared,cfg):
    value=measure(prepared,cfg)
    if len(canonical(prepared.body).encode())>32*1024*1024:raise ValueError('实际请求超过32MiB物理大小上限')
    limit=int(cfg.get('context_limit',100000))
    if value.input_budget_value+value.reserved_output>limit:
        from .context_runtime import ContextCapacityError
        raise ContextCapacityError(f'实际端点请求容量不足；输入估算{value.input_budget_value}、输出预留{value.reserved_output}、接口上限{limit}，'
                         '包含消息、工具、响应Schema和输出预留，未发送请求')
    return value


def input_estimate(system,user,cfg=None,images=None):
    """Preparation and final-send gates use the same registered measurement."""
    from .optimization import enabled
    if not enabled('tokens'):
        from .source_payload import legacy_token_upper_bound as token_upper_bound
        return token_upper_bound(system,user)
    from . import provider
    from .provider_request import prepare
    cfg=cfg or provider.config()
    prepared=prepare(system,user,cfg,images,key=provider.get_key())
    return measure(prepared,cfg).input_budget_value


def calibrate(measurement,usage):
    reported=usage.get('input_tokens') if isinstance(usage,dict) else None
    return {'estimated':measurement.input_budget_value,'reported':reported,
        'deviation':reported-measurement.input_budget_value if type(reported) is int else None,'exact':False}


def record_result(task,run_id,result):
    from .context_receipts import load,save
    row=db.one('SELECT d.measurement_receipt_id FROM provider_attempt_details d JOIN provider_attempts a ON a.id=d.attempt_id JOIN request_intent_runs r ON r.intent_id=a.intent_id WHERE r.generation_run_id=? ORDER BY a.ordinal DESC LIMIT 1',(run_id,))
    if not row:return
    _,raw=load(task['project_id'],row['measurement_receipt_id']);measurement=WireMeasurementV1.model_validate(raw)
    calibration=calibrate(measurement,result.get('usage'))
    save(task,'request','token_calibration',calibration,scope_key=run_id)
    if measurement.tokenizer_fingerprint and type(calibration['reported']) is int and calibration['reported']>measurement.input_budget_value:
        registry=db.setting('tokenizer_registry',{})
        for entry in registry.values():
            if entry.get('asset_fingerprint')==measurement.tokenizer_fingerprint:entry.update(disabled=True,reason='observed_underestimate',run_id=run_id)
        db.set_setting('tokenizer_registry',registry)
