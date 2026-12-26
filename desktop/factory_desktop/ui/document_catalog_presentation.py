"""Pure presentation helpers for the document catalogue; never mutate library data.

The catalogue only advertises labels and revisions supplied by Documents.
No full-text/OCR result is inferred from a document title or filename.
"""


def matches_document(query, category_filter, document, revisions):
    """Filter by confirmed metadata and revision filenames, case-insensitively."""
    if category_filter and document.get('category', 'OTHER') != category_filter:
        return False
    term = query.strip().casefold()
    if not term:
        return True
    parts = (
        document.get('display_name', ''), document.get('category_label', ''),
        document.get('subcategory', ''),
        *(revision.get('source_name', '') for revision in revisions),
    )
    return any(term in str(part).casefold() for part in parts)


def document_details(document, revision_count):
    """Produce a factual compact descriptor for the selected document."""
    category = document.get('category_label') or 'Категория не указана'
    linked_count = document.get('_ux_link_count')
    data = [category, f'Редакций: {revision_count}']
    if linked_count is not None:
        data.append(f'Привязок: {linked_count}')
    if document.get('is_primary_document'):
        data.append('Основной документ')
    if document.get('primary_revision_id'):
        data.append('Основная редакция назначена')
    return '  ·  '.join(data)
