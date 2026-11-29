"""Replayable PPT objects; geometry never pretends to be a semantic verdict."""
import hashlib,re
from xml.etree import ElementTree as E
VERSION='rule.source.objects.v1'
NS={'a':'http://schemas.openxmlformats.org/drawingml/2006/main','p':'http://schemas.openxmlformats.org/presentationml/2006/main','r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
def graph(z,part,rels,native_text,notes=''):
    tree=E.fromstring(z.read(part));nodes=[];edges=[];cursor=0
    def visit(element,parent=None):
        nonlocal cursor
        tag=element.tag.rsplit('}',1)[-1]
        if tag in ('sp','pic','graphicFrame','grpSp'):
            nv=element.find('.//p:cNvPr',NS);identity=part+'#'+(nv.get('id') if nv is not None else str(len(nodes)))
            xfrm=element.find('./p:spPr/a:xfrm',NS)
            if xfrm is None:xfrm=element.find('./p:xfrm',NS)
            if xfrm is None:xfrm=element.find('./p:grpSpPr/a:xfrm',NS)
            box=None
            if xfrm is not None:
                off=xfrm.find('a:off',NS);ext=xfrm.find('a:ext',NS)
                if off is not None and ext is not None:box=[int(off.get('x','0')),int(off.get('y','0')),int(ext.get('cx','0')),int(ext.get('cy','0'))]
            node={'id':identity,'kind':{'sp':'text_shape','pic':'image','graphicFrame':'graphic_object','grpSp':'group'}[tag],
                'parent_group':parent,'source_part':part,'bbox':box,'coordinate_system':'local_emu','semantic_status':'uninterpreted','text':''}
            if tag=='sp':node['text']='\n'.join(''.join(t.text or '' for t in p.findall('.//a:t',NS)) for p in element.findall('./p:txBody/a:p',NS)).strip()
            table=element.find('.//a:tbl',NS)
            if table is not None:
                node['kind']='table';node['cells']=[{'row':ri,'col':ci,'text':'\n'.join(''.join(t.text or '' for t in p.findall('.//a:t',NS)) for p in cell.findall('./a:txBody/a:p',NS)),'row_span':cell.get('rowSpan'),'col_span':cell.get('gridSpan')} for ri,row in enumerate(table.findall('./a:tr',NS)) for ci,cell in enumerate(row.findall('./a:tc',NS))]
            if node['text']:
                position=native_text.find(node['text'],cursor)
                if position<0:position=native_text.find(node['text'])
                if position>=0:node.update(char_start=position,char_end=position+len(node['text']));cursor=position+len(node['text'])
            node['images']=[]
            if tag!='grpSp':
                for blip in element.findall('.//a:blip',NS):
                    item=rels.get(blip.get('{'+NS['r']+'}embed'))
                    if item and item[0] in z.namelist():node['images'].append({'asset_part':item[0],'sha256':hashlib.sha256(z.read(item[0])).hexdigest(),'transcription_status':'not_inferred_from_presence'})
            nodes.append(node)
            if parent:edges.append({'from':parent,'to':identity,'kind':'contains'})
            if tag=='grpSp':
                for child in element:visit(child,identity)
            return
        for child in element:visit(child,parent)
    visit(tree)
    for before,after in zip(nodes,nodes[1:]):edges.append({'from':before['id'],'to':after['id'],'kind':'xml_order_not_verified_reading_order'})
    return {'schema':VERSION,'source_part':part,'nodes':nodes,'edges':edges,'notes':notes,'entire_slide_visually_verified':False}

def blocks(graph):
    return [{'kind':n['kind'],'start':n['char_start'],'end':n['char_end'],'object_id':n['id'],'bbox':n['bbox'],
        'heading_path':[],'parent_group':n['parent_group']} for n in graph['nodes'] if n.get('text') and 'char_start' in n]
