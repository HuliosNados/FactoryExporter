"""Bounded, read-only visual evidence from TIA SimaticML.

An abstract graph is NOT a LAD/FBD editor, and an HMI preview is NOT Runtime.
Only relationships and coordinates explicitly recorded in XML are represented.
No geometry, live state, screen image, or addresses are invented.
"""
from __future__ import annotations

import math
import re

MAX_NETWORKS = 100
MAX_NODES = 120
MAX_WIRES = 240
MAX_HMI_ITEMS = 160
MAX_COORD = 32000


def local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def own_attrs(element):
    """Direct AttributeList only; do not borrow values from a descendant object."""
    al = next((e for e in element if local(e.tag) == 'AttributeList'), None)
    if al is None:
        return {}
    return {local(e.tag): (e.text or '').strip() for e in al
            if len(e) == 0 and e.text and e.text.strip()}


def finite_number(value):
    if value is None:
        return None
    try:
        number = float(value)
        if not math.isfinite(number) or abs(number) > MAX_COORD:
            return None
        return number
    except (ValueError, TypeError):
        return None


def _symbol(element):
    names = []
    for e in element.iter():
        if local(e.tag) == 'Component' and e.get('Name'):
            names.append(e.get('Name'))
    return '.'.join(names[:12])[:160]


def extract_block_networks(header, language=''):
    """Return explicit FlgNet UIds and wire endpoints for a limited overview.

    Drawing order is a UI layout, NEVER a reconstruction of the LAD diagram.
    """
    if str(language).upper() not in ('LAD', 'FBD', 'KOP', 'FUP'):
        return []
    networks = []
    for unit in header.iter():
        if not local(unit.tag).endswith('CompileUnit'):
            continue
        if len(networks) >= MAX_NETWORKS:
            break
        source = next((e for e in unit.iter() if local(e.tag) == 'NetworkSource'), None)
        flg = next((e for e in source.iter() if local(e.tag) == 'FlgNet'), None) if source is not None else None
        if flg is None:
            continue
        nodes = []
        for group in flg:
            if local(group.tag) != 'Parts':
                continue
            for part in group:
                kind = local(part.tag)
                if kind not in ('Part', 'Access') or len(nodes) >= MAX_NODES:
                    continue
                uid = part.get('UId')
                if uid is None:
                    continue
                if kind == 'Part':
                    name = (part.get('Name') or 'Операция')[:96]
                    description = next(((' = ' + (v.text or '')[:80]) for v in part if local(v.tag) == 'TemplateValue' and v.text), '')
                else:
                    name = _symbol(part) or part.get('Scope') or 'Операнд'
                    description = part.get('Scope', '')[:70]
                nodes.append({'uid': str(uid), 'name': name, 'type': kind,
                              'detail': description,
                              'negated_pins': [str(e.get('Name') or '') for e in part
                                               if local(e.tag) == 'Negated'] if kind == 'Part' else []})
        available = {n['uid'] for n in nodes}
        links = []
        raw_wires = []
        total_wires = 0
        for group in flg:
            if local(group.tag) != 'Wires':
                continue
            for wire in group:
                if local(wire.tag) != 'Wire':
                    continue
                total_wires += 1
                if len(links) >= MAX_WIRES:
                    continue
                endpoints=[]
                raw_ends=[]
                for connector in wire:
                    raw_ends.append({'kind': local(connector.tag),
                                     'uid': str(connector.get('UId') or ''),
                                     'pin': str(connector.get('Name') or '')[:64]})
                    if local(connector.tag) not in ('NameCon', 'IdentCon'):
                        continue
                    uid = connector.get('UId')
                    if uid is not None and str(uid) in available:
                        endpoints.append({'uid': str(uid), 'pin': str(connector.get('Name') or '')[:64]})
                raw_wires.append({'wire_uid': str(wire.get('UId') or ''), 'endpoints':raw_ends})
                if len(endpoints) >= 2:
                    links.append({'wire_uid': str(wire.get('UId') or ''), 'endpoints':endpoints})
        title = own_attrs(unit).get('Name') or own_attrs(unit).get('Title') or 'Сеть ' + str(len(networks) + 1)
        networks.append({'number': len(networks) + 1, 'title': title[:180],
                         'language': str(language).upper(),
                         'nodes': nodes, 'links': links, 'raw_wires': raw_wires,
                         'wire_count': total_wires,
                         'limited': len(nodes) >= MAX_NODES or total_wires > MAX_WIRES})
    return networks


# Openness XML contains several related localization representations.
# Take translations only from a screen item's own text/caption compositions;
# never borrow translations from unrelated descendants or adjacent objects.
_LANG_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$", re.I)


def _lang_code(value):
    candidate = str(value or '').strip().replace('_', '-')
    if not _LANG_RE.fullmatch(candidate):
        return None
    pieces = candidate.split('-')
    return pieces[0].lower() + ''.join('-' + (part.upper() if len(part) == 2 else part) for part in pieces[1:])


def _screen_item_translations(obj):
    """Only verified inline translations of a visible Text/Caption property.

    Cross-file text references are deliberately not resolved here: doing so
    would require authenticated project-level relationships and exact sources.
    """
    result = {}
    for branch in obj:
        if local(branch.tag) != 'ObjectList':
            continue
        for multi in branch:
            typ = local(multi.tag).casefold()
            if typ not in ('multilingualtext', 'multilanguagetext'):
                continue
            comp = str(multi.get('CompositionName') or '').casefold()
            if comp not in ('text', 'caption', 'label', 'displaytext', 'buttontext', 'textitems'):
                continue
            for leaf in multi.iter():
                if local(leaf.tag).casefold() not in ('multilingualtextitem', 'multilanguagetextitem', 'multilanguagetext'):
                    continue
                attrs = own_attrs(leaf)
                lang = _lang_code(attrs.get('Culture') or attrs.get('Language') or attrs.get('Lang') or leaf.get('Lang') or leaf.get('Culture') or leaf.get('Language'))
                value = attrs.get('Text') or (leaf.text or '').strip()
                if lang and value:
                    result.setdefault(lang, value[:512])
    # Some exports put <MultiLanguageText Lang="ru-RU">...</...>
    # directly under the visible text property in AttributeList.
    attrs_element = next((e for e in obj if local(e.tag) == 'AttributeList'), None)
    if attrs_element is not None:
        for prop in attrs_element:
            if local(prop.tag).casefold() not in ('text', 'caption', 'displaytext', 'buttontext'):
                continue
            for item in prop.iter():
                if local(item.tag).casefold() != 'multilanguagetext':
                    continue
                lang = _lang_code(item.get('Lang') or item.get('Culture'))
                if lang and item.text and item.text.strip():
                    result.setdefault(lang, item.text.strip()[:512])
    return result


# Only object-local, explicitly named tag references are a reliable binding.
# Cross-document resolution is intentionally not attempted here.
_HMI_TAG_LINKS = {'processvalue', 'tag', 'taglink', 'tagreference',
                  'variable', 'hmitag', 'processtag'}


def _hmi_tag_binding(obj):
    """Return a literal tag link name from this screen item's own LinkList.

    A reference in an unrelated nested HMI object is not treated as a
    binding of the parent item. The returned value is not a live signal.
    """
    for branch in obj:
        if local(branch.tag) != 'LinkList':
            continue
        for link in branch:
            if local(link.tag).casefold() not in _HMI_TAG_LINKS:
                continue
            for field in link:
                if local(field.tag) in ('Name', 'TagName', 'Path') and field.text and field.text.strip():
                    value = field.text.strip()
                    if len(value) <= 256:
                        return value
    return ''


def extract_hmi_screen(header):
    """Return positioned HMI elements; no image or styling is invented.

    Objects without complete explicit Left/Top/Width/Height remain in the
    regular element table, not on the coordinate canvas.
    """
    attrs = own_attrs(header)
    width, height = finite_number(attrs.get('Width')), finite_number(attrs.get('Height'))
    if width is not None and width <= 0: width = None
    if height is not None and height <= 0: height = None
    items = []
    discovered_languages = set()
    missing = 0
    total = 0
    # Use actual screen-object lists; internal property subobjects are not
    # assumed to be independent, drawable items.
    for listing in header.iter():
        if local(listing.tag) != 'ObjectList':
            continue
        for obj in listing:
            if not local(obj.tag).casefold().startswith('hmi.'):
                continue
            kind = local(obj.tag)
            if kind.casefold() in ('hmi.screen.screen', 'hmi.screen.screentemplate'):
                continue
            total += 1
            obj_attrs = own_attrs(obj)
            if not any(k in obj_attrs for k in ('Left','Top','Width','Height')):
                missing += 1
                continue
            if len(items) >= MAX_HMI_ITEMS:
                continue
            left = finite_number(obj_attrs.get('Left'))
            top = finite_number(obj_attrs.get('Top'))
            w = finite_number(obj_attrs.get('Width'))
            h = finite_number(obj_attrs.get('Height'))
            if (left is None or top is None or w is None or h is None or
                    w <= 0 or h <= 0 or left < 0 or top < 0):
                missing += 1
                continue
            if len(items) >= MAX_HMI_ITEMS:
                continue
            name = obj_attrs.get('Name') or obj_attrs.get('ObjectName') or kind.rsplit('.',1)[-1]
            visible_text = (obj_attrs.get('Text') or obj_attrs.get('Caption')
                            or obj_attrs.get('DisplayText') or '')
            binding = _hmi_tag_binding(obj)
            translations = _screen_item_translations(obj)
            discovered_languages.update(translations)
            items.append({'name':name[:120], 'type':kind[:128], 'text': visible_text[:200],
                          'translations':translations, 'tag_binding':binding,
                          'left':left, 'top':top, 'width':w, 'height':h})
    if not items:
        return None
    # No claim about the canvas resolution if screen dimensions are absent.
    return {'items':items, 'screen_width':width, 'screen_height':height,
            'languages':sorted(discovered_languages),
            'missing_geometry':missing,'limited':total>len(items)+missing}
