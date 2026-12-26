"""Repeatable acceptance of bundled library widgets using isolated synthetic data."""
import hashlib,json,os,sqlite3,tempfile,time,uuid
from pathlib import Path
from contextlib import closing


def _pdf(text):
    stream=('BT /F1 12 Tf 40 100 Td ('+text+') Tj ET').encode('ascii')
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream']
    data=b'%PDF-1.4\n';offsets=[]
    for index,obj in enumerate(objects,1):offsets.append(len(data));data+=str(index).encode()+b' 0 obj\n'+obj+b'\nendobj\n'
    xref=len(data);data+=b'xref\n0 6\n0000000000 65535 f \n'+b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets)
    return data+b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'+str(xref).encode()+b'\n%%EOF\n'


def _fixture(root,*,include_system_revision=False):
    from coordinator.files import canonical
    from coordinator.pack_catalog import initialise
    from coordinator.pack_documents import Documents
    from factory_desktop.services.pack_sources import scan_saved_packs,register_saved_packs
    workspace=root/'Workspace';workspace.mkdir();destination=root/'Legacy';destination.mkdir()
    job=str(uuid.uuid4());member=f'state/jobs/tia_v17/{job}/FB20.xml'
    raw=workspace/member;raw.parent.mkdir(parents=True);raw.write_bytes(b'<Document><SW.Blocks.FB ID="20"><Name>MotorStart</Name></SW.Blocks.FB></Document>')
    request=dict(source=dict(format='TIA_PORTAL',path='C:/Synthetic/PLC.ap17',exact_version='17',display_name='КМ5'),identity={'scope':'PROJECT_ONLY'},delivery={'destination':str(destination)})
    receipt=dict(schema='factory-job-receipt-v2',job_id=job,execution_kind='NATIVE',native_verified=True,audit={'kind':'NATIVE','verified':True},request=request,
        result={'schema':'factory-tia-v17-result-v1','files':[dict(path=member,sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),bytes=raw.stat().st_size)]})
    # Synthetic receipt exercises existing compatibility readers; it is never
    # represented as a real NATIVE export in the acceptance report.
    path=workspace/f'state/jobs/receipts/{job}.json';path.parent.mkdir();path.write_bytes(canonical(receipt))
    details=dict(sealed=True,cleanup_proven=True,receipt={'path':path.relative_to(workspace).as_posix(),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    with closing(sqlite3.connect(workspace/'state/jobs/queue.sqlite')) as db:
        db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
        db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(job,'PARTIAL',json.dumps(request),json.dumps(details),'2026-11-21T00:00:00Z'));db.commit()
    catalog=initialise(root/'Library A');register_saved_packs(catalog,scan_saved_packs(workspace,destination))
    pack=catalog.list_projects()[0];pid=pack['project_pack_id'];system=catalog.create_system('Линия 1',[pid])
    pdf=root/'Схема 你好.pdf';pdf.write_bytes(_pdf('MotorStart drawing'))
    docs=Documents(catalog);revision=docs.import_pdf(pdf,project_ids=[pid]);docs.set_primary_revision(pid,revision['document_id'],revision['revision_id'])
    docs.set_category(revision['document_id'],'ELECTRICAL','24V');docs.set_primary_document(pid,revision['document_id'])
    system_pdf=root/'Схема системы 你好.pdf';system_pdf.write_bytes(_pdf('SystemOnlyNeedle system wiring'))
    system_revision=docs.import_pdf(system_pdf,system_ids=[system['system_id']])
    docs.set_primary_revision(document_id=system_revision['document_id'],revision_id=system_revision['revision_id'],system_id=system['system_id'])
    docs.set_category(system_revision['document_id'],'ELECTRICAL','System')
    docs.set_primary_document(document_id=system_revision['document_id'],system_id=system['system_id'])
    result=(workspace,destination,catalog,pid,system,revision)
    return (*result,system_revision) if include_system_revision else result


def run(output):
    from PySide6.QtCore import Qt,QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication,QFileDialog,QDialog,QDialogButtonBox,QMessageBox,QPushButton
    from unittest.mock import patch
    from coordinator.files import digest
    from coordinator.pack_catalog import initialise
    from coordinator.pack_transfer import export_packs,import_packs
    from coordinator.pack_index import get_active_index
    from factory_desktop.services.pack_sources import merge_saved_catalog
    from factory_desktop.services.pack_payloads import resolve_payloads
    from factory_desktop.ui.window import MainWindow
    from factory_desktop.ui.index_selection import IndexSelection
    from factory_desktop.ui.library_relocation import LibraryRelocation
    from factory_desktop.ui.pack_transfer import PackTransfer
    from factory_desktop.services.library_selection import selection_catalog
    import sys,traceback
    output=Path(output).absolute();output.mkdir(parents=True,exist_ok=True)
    report=dict(kind='FROZEN_QT_OFFLINE_ACCEPTANCE' if getattr(sys,'frozen',False) else 'SOURCE_WINDOWS_QT_OFFLINE_ACCEPTANCE',
                native_export_qualified=False,synthetic_fixture=True,checks=[],errors=[])
    app=QApplication.instance() or QApplication([]);app.setStyle('Fusion')
    from PySide6.QtGui import QFontDatabase
    for font in ('arial.ttf','arialbd.ttf','consola.ttf'):
        QFontDatabase.addApplicationFont(str(Path(os.environ.get('SystemRoot','C:/Windows'))/'Fonts'/font))
    windows=[]
    previous_exception_hook=sys.excepthook
    def qt_exception(kind,error,tb):report['errors'].append('Unhandled Qt callback:\n'+''.join(traceback.format_exception(kind,error,tb)))
    sys.excepthook=qt_exception
    def require(value,label):
        if not value:raise AssertionError(label)
        report['checks'].append(label)
    def drain(tasks):
        deadline=time.monotonic()+30;settled=None
        while time.monotonic()<deadline:
            app.processEvents();time.sleep(.005)
            if tasks.active:settled=None
            elif settled is None:settled=time.monotonic()
            elif time.monotonic()-settled>.25:return
        raise TimeoutError('Фоновая операция не завершилась за 30 секунд')
    def index_items(tree,kind):
        """Find real hierarchy nodes, never mistake a System/project for a hit."""
        def descend(item):
            data=item.data(0,Qt.ItemDataRole.UserRole)
            if isinstance(data,dict) and data.get('node_kind')==kind:yield item
            for number in range(item.childCount()):yield from descend(item.child(number))
        return [item for number in range(tree.topLevelItemCount()) for item in descend(tree.topLevelItem(number))]
    try:
        with tempfile.TemporaryDirectory(prefix='fe-library-acceptance-') as folder:
            root=Path(folder);workspace,destination,catalog,pid,system,revision,system_revision=_fixture(root,include_system_revision=True)
            original={p:digest(p) for base in (workspace,destination) for p in base.rglob('*') if p.is_file()}
            archive=root/'Full.zip';export_packs(catalog,archive,[pid],system_ids=[system['system_id']],resolver=lambda v:list(resolve_payloads(catalog,v,workspace)))
            portable=initialise(root/'Перенос 你好');import_report=import_packs(portable,archive)
            require(not import_report['errors'],'Backend self-contained RAW/PDF/System transfer')
            window=MainWindow(workspace=root/'Isolated UI',auto_load=False);windows.append(window);window.show();window.nav.setCurrentRow(2)
            panel=window.engineering_browser;panel._catalog=portable;panel._root=str(portable.root);panel._destination=str(destination)
            scan=merge_saved_catalog(portable,{'projects':[],'warnings':[]});panel.apply_catalog(scan);tasks=panel.tasks
            for theme in ('light','dark'):
                window.set_theme(theme);QTest.qWait(750)
                for width,height in ((1480,920),(1180,780),(980,680)):
                    window.resize(width,height);panel.show_catalogue();QTest.qWait(40)
                    require(window.grab().save(str(output/f'{theme}_{width}_catalog.png')),f'{theme} catalog {width} screenshot')
                window.resize(1480,920);panel.catalogue.mode.setCurrentIndex(0);panel.catalogue.search.setText('КМ5');app.processEvents()
                card=panel.catalogue.system_cards.get(system['system_id'])
                visible_projects={panel.catalogue.model.index(n,0).data(Qt.ItemDataRole.UserRole)['project_pack_id']
                                  for n in range(panel.catalogue.model.rowCount())}
                require(card is not None and pid in card.project_links and card.expanded and pid in visible_projects,
                        f'{theme} project search through System membership')
                link=card.project_links[pid];panel.catalogue.scroll.ensureWidgetVisible(link);app.processEvents()
                QTest.mouseClick(link,Qt.MouseButton.LeftButton);drain(tasks)
                require(panel.stack.currentWidget() is panel.versions_page and panel._current==pid
                        and panel.catalogue.selected_route()==('project',pid,system['system_id']),
                        f'{theme} System card opens canonical pack overview without automatic RAW')
                QTest.mouseClick(panel.back,Qt.MouseButton.LeftButton);app.processEvents()
                require(panel.stack.currentWidget() is panel.catalogue and panel.catalogue.selected_route()==('project',pid,system['system_id']),
                        f'{theme} viewer back returns to selected System card context')
                panel.catalogue.search.clear();app.processEvents()
                table=panel.catalogue.project_table
                row=next(n for n in range(panel.catalogue.model.rowCount())
                         if panel.catalogue.model.index(n,0).data(Qt.ItemDataRole.UserRole)['project_pack_id']==pid)
                selected=panel.catalogue.model.index(row,0);panel.catalogue.scroll.ensureWidgetVisible(table);app.processEvents()
                QTest.mouseClick(table.viewport(),Qt.MouseButton.LeftButton,pos=table.visualRect(selected).center());drain(tasks)
                require(panel.stack.currentWidget() is panel.versions_page and panel._current==pid
                        and panel.catalogue.selected_route()==('project',pid,''),
                        f'{theme} all-project row opens the same canonical overview without automatic RAW')
                QTest.mouseClick(panel.back,Qt.MouseButton.LeftButton);app.processEvents()
                require(panel.stack.currentWidget() is panel.catalogue,f'{theme} all-project viewer back returns to catalogue')
                panel.show_versions(pid);version_card=panel.project_pack.version_cards[0][1]
                version_button=next(button for button in version_card.findChildren(QPushButton) if button.text()=='Открыть')
                panel.project_pack.scroll.ensureWidgetVisible(version_card);app.processEvents()
                QTest.mouseClick(version_button,Qt.MouseButton.LeftButton);drain(tasks)
                require(panel.stack.currentWidget() is panel.raw_browser and panel.raw_version.currentData()['version_id']==panel._packs[pid]['versions'][0]['version_id'],
                        f'{theme} visible version card opens exact saved RAW')
                QTest.mouseClick(panel.back,Qt.MouseButton.LeftButton);app.processEvents()
                panel.show_versions(pid);panel.open_selected();drain(tasks)
                require(panel.stack.currentWidget() is panel.raw_browser and bool(panel.raw_browser._available_raws)
                        and panel.raw_version.currentData()['version_id']==panel._packs[pid]['versions'][0]['version_id'],
                        f'{theme} portable RAW open without original workspace')
                raw_id=next(iter(panel.raw_browser._available_raws));panel.raw_browser.select_raw(raw_id);drain(tasks)
                require(panel.raw_browser.preview.source_pager.isVisible(),f'{theme} selected XML paged preview')
                window.grab().save(str(output/f'{theme}_raw.png'))
                panel.documents.refresh(pid,open_revision_id=revision['revision_id']);panel.stack.setCurrentWidget(panel.documents);drain(tasks)
                require(not panel.documents.image.pixmap().isNull(),f'{theme} bundled PDFium render')
                panel.documents.thumbnails_toggle.setChecked(True);drain(tasks)
                require(panel.documents.thumbnails.isVisible(),f'{theme} explicit PDF thumbnails')
                panel.documents.search.setText('MotorStart');panel.documents.find_text();drain(tasks)
                require(panel.documents.results.topLevelItemCount()>0,f'{theme} PDF text search')
                window.grab().save(str(output/f'{theme}_pdf.png'))
            metadata=selection_catalog(portable,list(panel._packs.values()),[pid]);selection=IndexSelection(metadata,window)
            selection.select_primary();choices=selection.choices();selection.close()
            require(any(c.get('revision_id') for c in choices) and any(c.get('receipt_sha256') for c in choices),'Exact RAW/PDF UI source selection')
            panel._index_choices=choices;panel.stack.setCurrentWidget(panel.index_browser);QTest.mouseClick(panel.index_browser.build,Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.index_browser.snapshots.count()==1,'UI index built from selected RAW and PDF')
            require(get_active_index(portable) is None,'Index activation remains explicit')
            panel.index_browser.search.setText('MotorStart');panel.index_browser.find();drain(tasks)
            require(bool(index_items(panel.index_browser.results,'system')),'Index explorer shows saved System membership')
            for item in index_items(panel.index_browser.results,'project'):item.setExpanded(True)
            drain(tasks)
            hits=index_items(panel.index_browser.results,'object')
            raw_hits=[item for item in hits if item.data(0,Qt.ItemDataRole.UserRole)['hit'].get('version_id')]
            pdf_hits=[item for item in hits if item.data(0,Qt.ItemDataRole.UserRole)['hit'].get('revision_id')]
            require(bool(raw_hits) and bool(pdf_hits),'UI search covers RAW and PDF')
            panel.index_browser.results.setCurrentItem(raw_hits[0]);drain(tasks)
            require(bool(panel.index_browser.text.toPlainText()),'Full selected index text preview')
            exact_raw=raw_hits[0].data(0,Qt.ItemDataRole.UserRole)['hit']
            QTest.mouseClick(panel.index_browser.original,Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.stack.currentWidget() is panel.raw_browser and panel.raw_browser.selected_raw().get('metadata',{}).get('index_version_id')==exact_raw['version_id'],
                    'Hierarchical index opens exact protected RAW source')
            panel.stack.setCurrentWidget(panel.index_browser);panel.index_browser.results.setCurrentItem(pdf_hits[0]);drain(tasks)
            exact_pdf=pdf_hits[0].data(0,Qt.ItemDataRole.UserRole)['hit']
            QTest.mouseClick(panel.index_browser.original,Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.stack.currentWidget() is panel.documents and panel.documents._revision==exact_pdf['revision_id']
                    and panel.documents.page.value()==exact_pdf['provenance']['page_index']+1,
                    'Hierarchical index opens exact protected PDF revision and page')
            panel.stack.setCurrentWidget(panel.index_browser)
            with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes):panel.index_browser.action('activate')
            drain(tasks);require(get_active_index(portable) is not None,'UI manual index activation')
            window.grab().save(str(output/'dark_index.png'))
            transfer=panel.transfer;transfer.refresh(list(panel._packs.values()),portable.list_systems());panel.stack.setCurrentWidget(transfer)
            for index in range(transfer.tree.topLevelItemCount()):
                item=transfer.tree.topLevelItem(index)
                if item.data(0,Qt.ItemDataRole.UserRole)==('project',pid):item.setCheckState(0,Qt.CheckState.Checked)
            ui_archive=root/'UI export.zip'
            with patch.object(QFileDialog,'getSaveFileName',return_value=(str(ui_archive),'ZIP')):
                QTest.mouseClick(transfer.export,Qt.MouseButton.LeftButton);drain(tasks)
            require(ui_archive.is_file(),'UI export produces checked archive')
            manual_archive=root/'UI manual.pdf.zip';transfer.mode.setCurrentIndex(transfer.mode.findData('manual'));transfer.include_raw.setChecked(False)
            def accept_selection():
                dialog=app.activeModalWidget()
                if isinstance(dialog,IndexSelection):
                    dialog.select_primary();buttons=dialog.findChild(QDialogButtonBox)
                    QTest.mouseClick(buttons.button(QDialogButtonBox.StandardButton.Ok),Qt.MouseButton.LeftButton)
            QTimer.singleShot(20,accept_selection)
            with patch.object(QFileDialog,'getSaveFileName',return_value=(str(manual_archive),'ZIP')):
                QTest.mouseClick(transfer.export,Qt.MouseButton.LeftButton);drain(tasks)
            from coordinator.pack_transfer import inspect_archive
            inspected=inspect_archive(manual_archive)['manifest']
            require(not inspected['raw_included'] and inspected['documents_included'],'Actual manual selection dialog exports PDF without RAW')
            target=initialise(root/'UI import');importer=PackTransfer(tasks,lambda:target,lambda ids:target,lambda c,v:[],window);windows.append(importer);importer.show()
            with patch.object(QFileDialog,'getOpenFileName',return_value=(str(ui_archive),'ZIP')):
                QTest.mouseClick(importer.inspect,Qt.MouseButton.LeftButton);drain(tasks)
            require(importer.apply.isEnabled(),'Import archive review before commit')
            def accept_plan():
                dialog=app.activeModalWidget()
                if isinstance(dialog,QDialog):
                    buttons=dialog.findChild(QDialogButtonBox)
                    if buttons:QTest.mouseClick(buttons.button(QDialogButtonBox.StandardButton.Ok),Qt.MouseButton.LeftButton)
            QTimer.singleShot(20,accept_plan)
            QTest.mouseClick(importer.apply,Qt.MouseButton.LeftButton);drain(tasks)
            require(len(target.list_versions(pid))==1,'UI reviewed import registers RAW version')
            from coordinator.pack_documents import Documents
            require(Documents(target).get_primary_document(pid,'ELECTRICAL','24V')['document_id']==revision['document_id'],'Document category and primary document survive UI transfer')
            require(target.get_project(pid).get('has_new_arrivals'),'Persistent new-arrival marker')
            relocated=[];move=LibraryRelocation(tasks,target,None,lambda p:None,relocated.append,window);windows.append(move);move.show()
            move.target.setText(str(root/'Переезд 你好'));QTest.mouseClick(move.plan_button,Qt.MouseButton.LeftButton);drain(tasks)
            require(move.copy_button.isEnabled(),'Relocation plan reviewed before copy')
            QTest.mouseClick(move.copy_button,Qt.MouseButton.LeftButton);drain(tasks)
            require(bool(relocated) and relocated[0].library_id==target.library_id,'UI relocation preserves library UUID')
            require(target.root.exists(),'Relocation retains old root')
            require(Documents(relocated[0]).get_primary_document(pid,'ELECTRICAL','24V')['document_id']==revision['document_id'],'Relocation preserves document preference IDs')
            require(all(p.is_file() and digest(p)==pin for p,pin in original.items()),'Synthetic original RAW/receipt bytes unchanged')
            # Keep all 49 earlier acceptance checks before extending the scenario.
            if len(report['checks'])<49:raise AssertionError('The preceding 49 library acceptance checks did not complete.')
            from coordinator.pack_index import get_index,list_indexes,verify_index
            sid=system['system_id'];system_rid=system_revision['revision_id'];system_did=system_revision['document_id'];system_docs=Documents(portable)
            require(not Documents(catalog).list_links(system_did) and not system_docs.list_links(system_did)
                    and system_docs.list_system_links(system_did)[0]['system_id']==sid,
                    'System-only PDF transfer preserves direct system scope without member-project links')
            require(digest(system_docs.resolve_revision(system_rid))==system_revision['sha256']
                    and system_docs.get_primary_document(system_id=sid,category='ELECTRICAL',subcategory='System')['document_id']==system_did,
                    'Transferred System PDF bytes and category primary retain exact IDs')
            panel.show_catalogue();panel.catalogue.search.clear();panel.catalogue.mode.setCurrentIndex(0);app.processEvents()
            card=panel.catalogue.system_cards[sid];title=card.findChild(QPushButton,'systemTitle')
            panel.catalogue.scroll.ensureWidgetVisible(title);app.processEvents();QTest.mouseClick(title,Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.stack.currentWidget() is panel.system_page and panel._current is None and panel._current_system==sid,
                    'Actual System card title opens System overview without choosing a member project')
            from factory_desktop.ui.pack_catalogue_view import ProjectLink
            members=panel.system_page.scroll.widget().findChildren(ProjectLink)
            require(len(members)==1 and members[0].accessibleName()==panel._packs[pid]['display_name'],
                    'System overview displays its explicit canonical project membership')
            window.grab().save(str(output/'dark_system_overview.png'))
            QTest.mouseClick(panel.system_page.tabs.buttons[1],Qt.MouseButton.LeftButton);drain(tasks)
            document_ids={panel.documents.tree.topLevelItem(n).data(0,Qt.ItemDataRole.UserRole)['document_id'] for n in range(panel.documents.tree.topLevelItemCount())}
            require(panel.stack.currentWidget() is panel.documents and panel.documents.project_id is None
                    and panel.documents.system_id==sid and document_ids=={system_did},
                    'System documentation tab lists only direct system PDFs with no Project ID')
            document=panel.documents.tree.topLevelItem(0);panel.documents.tree.setCurrentItem(document)
            QTest.mouseClick(panel.documents.tree.viewport(),Qt.MouseButton.LeftButton,pos=panel.documents.tree.visualItemRect(document).center())
            QTest.mouseDClick(panel.documents.tree.viewport(),Qt.MouseButton.LeftButton,pos=panel.documents.tree.visualItemRect(document).center());drain(tasks)
            require(panel.documents._view_name=='viewer' and panel.documents._revision==system_rid
                    and not panel.documents.image.pixmap().isNull() and panel.documents.page.maximum()==1,
                    'System PDF document row opens actual PDFium-rendered exact revision')
            if not panel.documents.search_toggle.isChecked():QTest.mouseClick(panel.documents.search_toggle,Qt.MouseButton.LeftButton)
            panel.documents.search.setText('SystemOnlyNeedle');QTest.mouseClick(panel.documents.find_button,Qt.MouseButton.LeftButton);drain(tasks)
            system_search_hits=[panel.documents.results.topLevelItem(n).data(0,Qt.ItemDataRole.UserRole) for n in range(panel.documents.results.topLevelItemCount())]
            require(bool(system_search_hits) and all(hit['revision_id']==system_rid and hit.get('system_id')==sid
                    and hit['source']=='EMBEDDED_TEXT' for hit in system_search_hits),
                    'System PDF UI text search returns scoped embedded-text hits without OCR')
            window.grab().save(str(output/'dark_system_pdf.png'))
            QTest.mouseClick(panel.documents.back_button,Qt.MouseButton.LeftButton);app.processEvents()
            require(panel.documents._view_name=='catalog' and panel.documents.system_id==sid,
                    'PDF back button returns to System document list')
            QTest.mouseClick(panel.up_button,Qt.MouseButton.LeftButton);app.processEvents()
            require(panel.stack.currentWidget() is panel.system_page and panel._current_system==sid,
                    'System document list level-up returns to System overview')
            QTest.mouseClick(panel.back,Qt.MouseButton.LeftButton);app.processEvents()
            require(panel.stack.currentWidget() is panel.catalogue and panel.catalogue.selected_route()==('system',sid),
                    'System overview back returns to its selected catalogue card')
            # Enter source selection through the real system-context navigation tab.
            card=panel.catalogue.system_cards[sid];title=card.findChild(QPushButton,'systemTitle')
            panel.catalogue.scroll.ensureWidgetVisible(title);app.processEvents();QTest.mouseClick(title,Qt.MouseButton.LeftButton)
            index_button=panel.library_tabs[2]
            QTest.mouseClick(index_button,Qt.MouseButton.LeftButton);drain(tasks);selector=panel._index_selector
            wanted=[]
            for leaf in selector.leaves:
                choice=leaf.data(0,Qt.ItemDataRole.UserRole)[0];chosen=choice.get('system_id')==sid and choice.get('revision_id')==system_rid
                leaf.setCheckState(0,Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked)
                if chosen:wanted.append(choice)
            require(selector.isVisible() and wanted==[dict(system_id=sid,revision_id=system_rid)],
                    'Actual index source dialog offers exact System PDF without a fake Project ID')
            QTest.mouseClick(selector.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok),Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.stack.currentWidget() is panel.index_browser and panel._index_choices==wanted,
                    'System PDF source dialog preserves explicit system-only choices')
            previous_indexes={row['index_id'] for row in list_indexes(portable)};previous_active=get_active_index(portable)['index_id']
            QTest.mouseClick(panel.index_browser.build,Qt.MouseButton.LeftButton);drain(tasks)
            new_indexes=[row for row in list_indexes(portable) if row['index_id'] not in previous_indexes]
            require(len(new_indexes)==1 and new_indexes[0]['object_count']==1 and new_indexes[0]['selections']==wanted,
                    'UI builds an independent System PDF snapshot from exact selected sources')
            system_index=new_indexes[0]['index_id'];panel.index_browser.snapshots.setCurrentIndex(panel.index_browser.snapshots.findData(system_index));drain(tasks)
            require(get_active_index(portable)['index_id']==previous_active,
                    'Building System PDF index preserves explicit previous activation')
            panel.index_browser.search.setText('SystemOnlyNeedle');QTest.keyClick(panel.index_browser.search,Qt.Key.Key_Return);drain(tasks)
            system_nodes=index_items(panel.index_browser.results,'system_documents')
            for node in system_nodes:node.setExpanded(True)
            drain(tasks);hits=index_items(panel.index_browser.results,'object')
            require(len(system_nodes)==1 and len(hits)==1 and hits[0].data(0,Qt.ItemDataRole.UserRole)['hit'].get('system_id')==sid
                    and 'project_pack_id' not in hits[0].data(0,Qt.ItemDataRole.UserRole)['hit'],
                    'System index hierarchy separates direct system documentation from member projects')
            panel.index_browser.results.setCurrentItem(hits[0]);drain(tasks)
            require('SystemOnlyNeedle' in panel.index_browser.text.toPlainText(),'System index object selection loads exact indexed full text')
            exact_system_hit=hits[0].data(0,Qt.ItemDataRole.UserRole)['hit'];QTest.mouseClick(panel.index_browser.original,Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.stack.currentWidget() is panel.documents and panel.documents._revision==system_rid
                    and panel.documents.page.value()==exact_system_hit['provenance']['page_index']+1 and not panel.documents.image.pixmap().isNull(),
                    'System index exact-source jump opens pinned PDF revision and page')
            window.grab().save(str(output/'dark_system_index_pdf.png'))
            # Delete only the isolated synthetic logical group through its real dialog.
            panel.show_catalogue();card=panel.catalogue.system_cards[sid]
            delete_button=next(button for button in card.findChildren(QPushButton) if button.text()=='Удалить')
            panel.catalogue.scroll.ensureWidgetVisible(delete_button);app.processEvents();QTest.mouseClick(delete_button,Qt.MouseButton.LeftButton);app.processEvents()
            require(panel._removal.isVisible(),'System deletion opens the logical-group confirmation dialog')
            QTest.mouseClick(panel._removal.confirm_button,Qt.MouseButton.LeftButton);drain(tasks)
            require(not portable.list_systems() and bool(portable.get_project(pid)) and bool(portable.get_version(exact_raw['version_id']))
                    and not system_docs.list_system_links(system_did) and digest(system_docs.resolve_revision(system_rid))==system_revision['sha256'],
                    'Deleting temporary System retains Project RAW and immutable PDF bytes')
            require(verify_index(portable,system_index) and get_index(portable,system_index)['navigation']['systems'][0]['display_name']==system['display_name'],
                    'Deleted System remains named in its verified immutable index snapshot')
            try:system_docs.delete_revision(system_rid,confirm=True)
            except ValueError as error:protected='REFERENCE' in str(error)
            else:protected=False
            require(protected,'Index references still protect PDF after logical System deletion')
            panel.stack.setCurrentWidget(panel.index_browser);panel.index_browser.snapshots.setCurrentIndex(panel.index_browser.snapshots.findData(system_index));panel.index_browser.find();drain(tasks)
            for node in index_items(panel.index_browser.results,'system_documents'):node.setExpanded(True)
            drain(tasks);historical=index_items(panel.index_browser.results,'object');panel.index_browser.results.setCurrentItem(historical[0]);drain(tasks)
            QTest.mouseClick(panel.index_browser.original,Qt.MouseButton.LeftButton);drain(tasks)
            require(panel.stack.currentWidget() is panel.documents and panel.documents._revision==system_rid and panel.documents.system_id is None
                    and panel.documents.project_id is None and not panel.documents.image.pixmap().isNull(),
                    'Deleted-System snapshot opens the protected PDF as a saved library source')
            window.grab().save(str(output/'dark_deleted_system_source.png'))
            raw_packages=next(button for button in panel.documents.viewer_page.findChildren(QPushButton) if button.text()=='RAW-пакеты')
            QTest.mouseClick(raw_packages,Qt.MouseButton.LeftButton);app.processEvents()
            require(panel.stack.currentWidget() is panel.catalogue,'Saved PDF source catalogue breadcrumb works after its System deletion')
            for widget in reversed(windows):widget.close()
            drain(tasks)
    except Exception:
        report['errors'].append(traceback.format_exc())
        if windows and hasattr(windows[0],'engineering_browser'):
            panel=windows[0].engineering_browser
            report['last_ui_state']=dict(selected_raw=panel.raw_browser.selected_raw(),
                raw_message=panel.raw_browser.preview._message.text(),
                source_pager_visible=panel.raw_browser.preview.source_pager.isVisible(),
                current_page=panel.stack.currentWidget().metaObject().className(),
                document_project_id=panel.documents.project_id,document_system_id=panel.documents.system_id,
                document_view=panel.documents._view_name,document_revision=panel.documents._revision,
                document_mode=panel.documents.library_mode.currentIndex(),document_message=panel.documents.message.text(),
                index_status=panel.index_browser.status.text())
            windows[0].grab().save(str(output/'failure.png'))
    finally:
        sys.excepthook=previous_exception_hook
        for widget in reversed(windows):widget.close()
        if not report['errors'] and len(report['checks'])<49:report['errors'].append('Acceptance stopped before the preceding 49 meaningful checks completed.')
        report['successful']=not report['errors'];report['check_count']=len(report['checks']);report['original_minimum_check_count']=49
        (output/'LIBRARY_ACCEPTANCE.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if report['successful'] else 1
