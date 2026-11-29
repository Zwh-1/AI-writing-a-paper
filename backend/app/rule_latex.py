"""Translate supported frozen formatting properties into LaTeX source."""
def preamble_for_plan(plan,language='zh'):
    config=plan['config'];components=plan.get('components',{});number=lambda n:format(float(n),'g')
    lines=['\\geometry{'+','.join(side+'='+number(config['margin_'+side])+'mm' for side in ('top','bottom','left','right'))+'}',
           '\\setlength{\\parindent}{'+number(config.get('first_line_chars',2))+'em}']
    if language=='zh':
        lines+=['\\setmainfont{'+config['latin_font']+'}','\\setCJKmainfont{'+config['font']+'}']
        for level,name in ((1,'section'),(2,'subsection'),(3,'subsubsection')):
            style=components.get('heading_'+str(level),{})
            if not style:continue
            font='\\CJKfontspec{'+style.get('font',config['font'])+'}'
            size=number(style.get('font_size',12));leading=number(style.get('line_spacing_points',float(size)*1.3))
            bold='\\bfseries' if style.get('bold') else ''
            align='\\centering' if style.get('alignment')=='center' else '\\raggedright'
            lines.append('\\ctexset{'+name+'={format={'+align+font+'\\fontsize{'+size+'pt}{'+leading+'pt}\\selectfont'+bold+'}}}')
    size=number(config['font_size']);leading=number(config.get('line_spacing_points') or config['font_size']*config.get('line_spacing',1.5))
    lines.append('\\AtBeginDocument{\\fontsize{'+size+'pt}{'+leading+'pt}\\selectfont}')
    table=components.get('table_body',{})
    if table.get('outer_rule_points'):lines.append('\\IfFileExists{booktabs.sty}{\\setlength{\\heavyrulewidth}{'+number(table['outer_rule_points'])+'pt}}{}')
    if table.get('header_rule_points'):lines.append('\\IfFileExists{booktabs.sty}{\\setlength{\\lightrulewidth}{'+number(table['header_rule_points'])+'pt}}{}')
    return lines
