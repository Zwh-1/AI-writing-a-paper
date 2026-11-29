from lxml import etree as E
from app.docx_toc_pages import entries,match_pages,W


def test_toc_rows_do_not_match_their_own_cached_page_numbers():
    rows=[{'label':'1 绪论'},{'label':'1.1 研究背景与意义'},{'label':'2 相关技术'},{'label':'参考文献'}]
    pages=['封面','目录\n1 绪论 1\n1.1 研究背景与意义 1\n2 相关技术 9\n参考文献 20',
           '1 绪论\n1.1 研究背景与意义\n正文\n1','正文\n2',
           '2 相关技术\n正文\n3','参考文献\n条目\n4']
    assert match_pages(rows,pages)==[1,1,3,4]


def test_unmatched_heading_remains_unverified():
    assert match_pages([{'label':'1 绪论'},{'label':'1.1 未提供的标题'}],['1 绪论\n正文'])==[1,None]


def test_nested_pageref_retains_native_field_and_exact_result_nodes():
    xml=f'''<w:document xmlns:w="{W}"><w:body><w:p>
    <w:r><w:t>4.3 角色页面与接口组织</w:t></w:r>
    <w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGEREF _Toc1 \\h </w:instrText></w:r>
    <w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>14</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>
    </w:p></w:body></w:document>'''
    root=E.fromstring(xml.encode());row=entries(root)[0]
    assert row['label']=='4.3 角色页面与接口组织' and row['bookmark']=='_Toc1'
    assert [n.text for n in row['nodes']]==['14']
