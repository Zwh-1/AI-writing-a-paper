"""Execution descriptions derived from the actual provider/configuration owners."""
from dataclasses import dataclass,asdict
import os
from .. import security,parsing_service,deepseek_pool
from .admission import account_key,endpoint_key

@dataclass(frozen=True)
class ImplementationSpec:
    capability:str
    implementation_id:str
    input_contract:str
    output_contract:str
    granularities:tuple
    resource_group:str
    configured:bool
    location:str
    effects:str='candidate_only'
    idempotency:str='domain_checkpoint'
    cancellation:str='stop_new_work_and_collect_inflight'
    readiness:str='configuration_only_not_live_probe'


def catalog(pid):
    security.require_project(pid);items=[]
    def add(**fields):items.append(asdict(ImplementationSpec(**fields)))
    add(capability='ocr',implementation_id='windows-ocr' if os.name=='nt' else 'tesseract',input_contract='image.sha256.v1',output_contract='ocr.observation.v5',granularities=('page','image'),resource_group='local:ocr',configured=True,location='local')
    add(capability='native_parse',implementation_id='pdf-native',input_contract='document.original.v1',output_contract='parse.contract.v1',granularities=('file','page'),resource_group='local:pdfium',configured=True,location='local')
    for endpoint in deepseek_pool.config()['endpoints']:
        cfg=deepseek_pool._endpoint_to_provider(endpoint);key=deepseek_pool.endpoint_key(endpoint)
        add(capability='model',implementation_id=endpoint['id'],input_contract='model.prepared_request.v1',output_contract='model.response_receipt.v1',granularities=('segment','batch','chapter'),resource_group=account_key(cfg,key),configured=bool(key and endpoint.get('model') and endpoint.get('enabled',True)),location='remote')
    cfg=parsing_service.settings(pid)
    for name,value in cfg.get('providers',{}).items():
        configured=bool(value.get('url') and (name=='surya-local' or value.get('key_configured')))
        add(capability='parsing',implementation_id=name,input_contract='document.original.v1',output_contract='parse.contract.coverage.v1',granularities=('file',),resource_group=value.get('resource_group') or 'parser:'+name,configured=configured,location='local' if name=='surya-local' else 'remote')
    for name in ('keyword','vector','wiki','graph','project','guidance','rules'):
        add(capability='retrieval',implementation_id=name,input_contract='retrieval.authorized_scope.v1',output_contract='retrieval.candidate_refs.v1',granularities=('query',),resource_group='local:retrieval',configured=True,location='local',effects='read_only')
    return {'implementations':items,'scope':'按已有配置派生；configured不代表模型、语言包、索引或外部服务已通过运行验收。'}
