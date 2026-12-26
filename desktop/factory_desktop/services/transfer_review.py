"""Conservative metadata-only conflict classes; names never prove identity."""
from coordinator.files import canonical


def classify(project,existing,known_receipts=(),documents_pending=False):
    same=next((row for row in existing if row['project_pack_id']==project['project_pack_id']),None)
    if same is not None:
        if same['environment']!=project['environment'] or canonical(same['source_identity'])!=canonical(project['source_identity']):
            return 'IDENTITY_CONFLICT','Идентификатор относится к другому проекту','separate'
        incoming={version['receipt_sha256'] for version in project['versions']}
        if incoming.issubset(set(known_receipts)) and not documents_pending:
            return 'KNOWN_DATA','Все выбранные версии RAW уже есть','skip'
        return 'SAME_PROJECT','Тот же проект; выбранные версии и PDF будут добавлены по плану','skip'
    if any(row['display_name'].casefold()==project['display_name'].casefold() for row in existing):
        return 'NAME_ONLY','Совпало только имя; тождество не подтверждено','separate'
    return 'NEW_PROJECT','Новый проект','history'
