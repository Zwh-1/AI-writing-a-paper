import pytest
from app.exports import cover_title_text,keyword_soft_wrap


def test_cover_line_breaks_keep_every_title_character():
    title='基于可进化灵魂绑定代币的高校学生成长档案平台设计与实现'
    result=cover_title_text(title,['基于可进化灵魂绑定代币的','高校学生成长档案平台设计与实现'])
    assert result.replace('\n','')==title and result.count('\n')==1
    assert cover_title_text(title)==title


@pytest.mark.parametrize('lines',[['缺字'],['题','名','太','多'],['题\n名'],None])
def test_invalid_cover_title_split_is_not_a_title_rewrite(lines):
    if lines is None:assert cover_title_text('题名',lines)=='题名'
    else:
        with pytest.raises(ValueError):cover_title_text('题名',lines)


def test_keyword_wrap_is_lossless_and_idempotent():
    text='灵魂绑定代币；成长档案；可进化凭证；选择性披露；零知识证明'
    result=keyword_soft_wrap(text,3)
    assert result.replace('\n','')==text and result.count('\n')==1
    assert keyword_soft_wrap(result,3)==result
    assert result.splitlines()[1]=='选择性披露；零知识证明'
