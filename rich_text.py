import re

from markdown_it import MarkdownIt
from markdown_it.token import Token
from markupsafe import Markup


markdown = MarkdownIt('commonmark', {'html': False}).disable('image')
ticket = re.compile(r'\b[A-Z][A-Z0-9]+-[0-9]+\b')


def plain_title(text):
    return ''.join(token.content for token in markdown.parseInline(text)[0].children
                   if token.type in ('text', 'code_inline'))


def link_tickets(tokens, origin):
    result = []
    link_depth = 0
    for token in tokens:
        if token.type == 'link_open':
            link_depth += 1
        elif token.type == 'link_close':
            link_depth -= 1
        if token.type != 'text' or link_depth:
            result.append(token)
            continue
        cursor = 0
        for match in ticket.finditer(token.content):
            issue = match.group()
            result.extend([
                Token('text', '', 0, content=token.content[cursor:match.start()]),
                Token('link_open', 'a', 1, attrs={'href': f'{origin}/browse/{issue}'}),
                Token('text', '', 0, content=issue),
                Token('link_close', 'a', -1),
            ])
            cursor = match.end()
        result.append(Token('text', '', 0, content=token.content[cursor:]) if cursor else token)
    return result


def render(text, jira_origin='', inline=False):
    env = {}
    tokens = markdown.parseInline(text, env) if inline else markdown.parse(text, env)
    if jira_origin:
        for token in tokens:
            if token.type == 'inline':
                token.children = link_tickets(token.children, jira_origin)
    return Markup(markdown.renderer.render(tokens, markdown.options, env))
