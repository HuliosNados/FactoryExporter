"""View-only projection of confirmed hardware structure, not a topology inference."""
from .module_visual import module_visual


def hardware_summary(children):
    stations=[]
    for child in children:
        if child.get('kind')!='station':
            continue
        racks=[r for r in child.get('children',()) if r.get('kind')=='rack']
        modules=[m for rack in racks for m in rack.get('children',())]
        models=list(dict.fromkeys(m.get('name','') for m in modules if module_visual(m).kind=='cpu'))
        stations.append(dict(node=child,models=models,racks=len(racks),modules=len(modules)))
    return stations


def hardware_projection(node,children,preview):
    """Keep station navigation, move mounted modules to their actual rack view."""
    children=list(children)
    racks=[r for r in children if r.get('kind')=='rack']
    if racks:
        return dict(preview,racks=racks),[r for r in children if r.get('kind')!='rack']
    if node.get('kind') in ('hardware','group'):
        stations=hardware_summary(children)
        if stations:
            return dict(preview,hardware_stations=stations),children
    return preview,children
