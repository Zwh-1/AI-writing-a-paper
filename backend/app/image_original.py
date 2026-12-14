"""Keep standalone screenshots as one original page and reuse local OCR."""
import io
from PIL import Image, UnidentifiedImageError
from .security import put_blob

EXTENSIONS={'.png','.jpg','.jpeg','.webp','.bmp'}


def page(data,extension):
    try:
        with Image.open(io.BytesIO(data)) as image:
            width,height=image.size
            if width*height>40_000_000:raise ValueError('图片超过4000万像素，请裁剪后导入')
            image.verify()
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as error:
        raise ValueError('图片文件损坏或格式无效') from error
    return {'number':1,'title':'原始截图','text':'','notes':'图片内容与OCR候选需对照原图核对。',
            'images':[{'sha256':put_blob(data),'extension':extension,'name':'原始截图','width':width,'height':height}],
            'visual':True}
