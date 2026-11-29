"""Bar geometry and OCR-label association; values are never guessed from heights."""
import re
from collections import defaultdict
from statistics import median


def describe_bars(page,box,lines):
    candidates=[]
    for r in page.rects:
        w=r['x1']-r['x0'];h=r['bottom']-r['top'];color=r.get('non_stroking_color')
        if r.get('fill') and 2<w<(box[2]-box[0])*.18 and h>max(4,w*.8) and box[0]-2<=r['x0']<=box[2]+2 and box[1]-2<=r['top']<=box[3]+2:
            candidates.append({'bbox':[r['x0'],r['top'],r['x1'],r['bottom']],'color':str(color)})
    groups=defaultdict(list)
    for bar in candidates:groups[round(bar['bbox'][3]/2)].append(bar)
    bars=max(groups.values(),key=len) if groups else []
    if len(bars)<3:return {'bars':[],'status':'not_a_simple_bar_chart'}
    colors=list(dict.fromkeys(b['color'] for b in sorted(bars,key=lambda b:b['bbox'][0])));legends={};legend_regions={}
    for color in colors:
        markers=[r for r in page.rects if str(r.get('non_stroking_color'))==color and r['x1']-r['x0']>r['bottom']-r['top'] and r['x0']>=box[0] and r['x1']<=box[2] and r['top']>=box[1] and r['bottom']<=box[3]]
        if markers:
            r=min(markers,key=lambda r:r['top']);legend_regions[color]=[r['x0'],r['top'],r['x1'],r['bottom']];near=[l for l in lines if l['bbox'][0]>=r['x1']-2 and abs((l['bbox'][1]+l['bbox'][3])/2-(r['top']+r['bottom'])/2)<8]
            if near:legends[color]=min(near,key=lambda l:l['bbox'][0])['text']
    ordered=sorted(bars,key=lambda b:b['bbox'][0]);centers=[]
    for i in range(0,len(ordered),len(colors)):
        group=ordered[i:i+len(colors)];centers.append(median((b['bbox'][0]+b['bbox'][2])/2 for b in group))
    for i,b in enumerate(ordered):b.update(series=legends.get(b['color'],b['color']),category_index=i//max(1,len(colors)))
    return {'kind':'bar_chart','bars':ordered,'category_centers':centers,'legend':legends,'legend_regions':legend_regions,'data_status':'requires_ocr_labels'}


def map_rotated_box(box,width,height,angle):
    x,y,w,h=(box[k] for k in ('x','y','width','height'))
    if angle==270:return {'x':y,'y':height-x-w,'width':h,'height':w}
    if angle==90:return {'x':width-y-h,'y':x,'width':h,'height':w}
    return box


def associate_labels(geometry,numeric,base,origin):
    box=origin['bbox'];width,height=base['image_size'];sx=(box[2]-box[0])/width;sy=(box[3]-box[1])/height
    words=[]
    for line in numeric['lines']:
        for word in line.get('words',[]):
            if not re.fullmatch(r'\d{2,8}(?:\.\d+)?',word['text']):continue
            b=map_rotated_box(word['box'],width,height,270)
            words.append({'quote':word['text'],'value':float(word['text']),'bbox':[box[0]+b['x']*sx,box[1]+b['y']*sy,box[0]+(b['x']+b['width'])*sx,box[1]+(b['y']+b['height'])*sy]})
    categories={};baseline=median(b['bbox'][3] for b in geometry['bars'])
    for line in base['lines']:
        for word in line.get('words',[]):
            if not re.fullmatch(r'\d{1,4}',word['text']):continue
            b=word['box'];x=box[0]+(b['x']+b['width']/2)*sx;y=box[1]+(b['y']+b['height']/2)*sy
            if baseline<y<baseline+16:
                nearest=min(range(len(geometry['category_centers'])),key=lambda i:abs(geometry['category_centers'][i]-x))
                if abs(geometry['category_centers'][nearest]-x)<12:categories[nearest]=word['text']
    legend=dict(geometry.get('legend',{}))
    for color,marker in geometry.get('legend_regions',{}).items():
        choices=[]
        for line in base['lines']:
            ws=line.get('words',[])
            if not ws:continue
            left=min(w['box']['x'] for w in ws)*sx+box[0];right=max(w['box']['x']+w['box']['width'] for w in ws)*sx+box[0]
            y=median(w['box']['y']+w['box']['height']/2 for w in ws)*sy+box[1]
            if marker[2]-2<=left<marker[2]+100 and abs(y-(marker[1]+marker[3])/2)<7:choices.append((left-marker[2],line['text']))
        if choices:legend[color]=min(choices)[1]
    observations=[]
    for bar in geometry['bars']:
        b=bar['bbox'];cx=(b[0]+b[2])/2;matches=[]
        for w in words:
            r=w['bbox'];wx=(r[0]+r[2])/2
            if abs(wx-cx)<max(5,(b[2]-b[0])*.75) and b[1]-60<r[3]<b[1]+5:matches.append(w)
        if len(matches)!=1:continue
        w=matches[0];observations.append({'series':legend.get(bar['color'],bar['series']),'category_raw':categories.get(bar['category_index']),'category_index':bar['category_index'],'value':w['value'],'value_raw':w['quote'],'bar_bbox':b,'label_bbox':w['bbox'],'source_variant':'rotation_270_contrast_140','semantic_support':'not_checked','human_approval':False})
    scales=[o['value']/max(.01,o['bar_bbox'][3]-o['bar_bbox'][1]) for o in observations if o['value']>0]
    reference=median(scales) if scales else None
    for o in observations:
        ratio=o['value']/max(.01,o['bar_bbox'][3]-o['bar_bbox'][1]);o['geometry_consistent']=bool(reference and abs(ratio-reference)/reference<.03)
    return observations
