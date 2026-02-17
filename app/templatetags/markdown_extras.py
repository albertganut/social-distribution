import commonmark
import bleach
from django import template
from django.utils.safestring import mark_safe

register = template.Library()

#story #13: render commonmark
@register.filter(name='render_markdown')
def render_markdown(text, content_type):
    if content_type == 'text/markdown':
        parser = commonmark.Parser()
        ast = parser.parse(text)
        renderer = commonmark.HtmlRenderer()
        html = renderer.render(ast)
        
        #clean html for security
        tags = ['p', 'b', 'i', 'strong', 'em', 'h1', 'h2', 'h3', 'a', 'img', 'code', 'pre', 'ul', 'ol', 'li', 'blockquote']
        attrs = {'a': ['href'], 'img': ['src', 'alt', 'title']}
        clean = bleach.clean(html, tags=tags, attributes=attrs)
        
        return mark_safe(clean)
    return text