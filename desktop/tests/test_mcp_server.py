"""Synthetic unit and stdio protocol tests for coordinator.mcp_server."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from coordinator import mcp_server
from coordinator import pack_index
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class McpServerTests(unittest.TestCase):
    """Verify read-only MCP tool behavior, XML header parsing, PDF access, and stdio framing."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.library = initialise(self.root / 'Library')

        # Register two synthetic projects grouped under one synthetic system.
        self.plc_id = self.library.register_project(
            'Synthetic PLC', 'TIA_PORTAL', {'fixture': 'mcp_plc'}
        )['project_pack_id']
        self.hmi_id = self.library.register_project(
            'Synthetic HMI', 'TIA_PORTAL', {'fixture': 'mcp_hmi'}
        )['project_pack_id']
        self.system_id = self.library.create_system(
            'LINE_ALPHA', [self.plc_id, self.hmi_id]
        )['system_id']

        # Large <Interface> ahead of <Name>/<Number> mirrors real TIA Openness FB XML.
        big_interface = '\n'.join(
            f'          <Member Name="Tmp_{i}" Datatype="Bool" />' for i in range(400)
        )
        self.fb_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<Document>\n'
            '  <Engineering version="V17" />\n'
            '  <SW.Blocks.FB ID="0">\n'
            '    <AttributeList>\n'
            '      <Interface>\n'
            '        <Sections>\n'
            '          <Section Name="Static">\n'
            f'{big_interface}\n'
            '          </Section>\n'
            '        </Sections>\n'
            '      </Interface>\n'
            '      <Name>ConveyorControl</Name>\n'
            '      <Number>42</Number>\n'
            '      <ProgrammingLanguage>SCL</ProgrammingLanguage>\n'
            '    </AttributeList>\n'
            '    <ObjectList>\n'
            '      <Text>EmergencyStop interlock trips MainDriveFault when I0.1 is low.</Text>\n'
            '    </ObjectList>\n'
            '  </SW.Blocks.FB>\n'
            '</Document>\n'
        ).encode('utf-8')

        self.tag_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<Document>\n'
            '  <SW.Tags.PlcTag ID="1">\n'
            '    <AttributeList>\n'
            '      <DataTypeName>Bool</DataTypeName>\n'
            '      <LogicalAddress>%I0.1</LogicalAddress>\n'
            '      <Name>EmergencyStop_OK</Name>\n'
            '    </AttributeList>\n'
            '  </SW.Tags.PlcTag>\n'
            '</Document>\n'
        ).encode('utf-8')

        self.screen_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<Document>\n'
            '  <Hmi.Screen.Screen ID="2">\n'
            '    <AttributeList>\n'
            '      <Name>AlarmOverview</Name>\n'
            '      <Number>10</Number>\n'
            '    </AttributeList>\n'
            '    <Text>Displays MainDriveFault indicator and Reset button.</Text>\n'
            '  </Hmi.Screen.Screen>\n'
            '</Document>\n'
        ).encode('utf-8')

        self.plc_ver = self.library.add_version(
            self.plc_id,
            'a' * 64,
            {},
            '2026-11-25T10:00:00Z',
            len(self.fb_xml) + len(self.tag_xml),
            'VERIFIED',
            'COMPLETE',
            metadata={'raw_sha256s': [_sha256(self.fb_xml), _sha256(self.tag_xml)]},
        )['version_id']
        self.hmi_ver = self.library.add_version(
            self.hmi_id,
            'b' * 64,
            {},
            '2026-11-25T10:05:00Z',
            len(self.screen_xml),
            'VERIFIED',
            'COMPLETE',
            metadata={'raw_sha256s': [_sha256(self.screen_xml)]},
        )['version_id']

        selection = [
            {'project_pack_id': self.plc_id, 'version_id': self.plc_ver},
            {'project_pack_id': self.hmi_id, 'version_id': self.hmi_ver},
        ]
        objects = [
            {
                'object_id': 'raw/o_fb42/native.xml',
                'project_pack_id': self.plc_id,
                'version_id': self.plc_ver,
                'raw_sha256': _sha256(self.fb_xml),
                'kind': 'XML',
                'content': self.fb_xml,
                'provenance': {'member': 'raw/o_fb42/native.xml', 'name': 'native.xml'},
                'dependencies': [],
            },
            {
                'object_id': 'raw/o_tag1/native.xml',
                'project_pack_id': self.plc_id,
                'version_id': self.plc_ver,
                'raw_sha256': _sha256(self.tag_xml),
                'kind': 'XML',
                'content': self.tag_xml,
                'provenance': {'member': 'raw/o_tag1/native.xml', 'name': 'native.xml'},
                'dependencies': [],
            },
            {
                'object_id': 'raw/o_scr10/native.xml',
                'project_pack_id': self.hmi_id,
                'version_id': self.hmi_ver,
                'raw_sha256': _sha256(self.screen_xml),
                'kind': 'XML',
                'content': self.screen_xml,
                'provenance': {'member': 'raw/o_scr10/native.xml', 'name': 'native.xml'},
                'dependencies': [],
            },
        ]

        # Attach a synthetic PDF document if PDFium is available in this environment.
        self.pdf_revision_id = None
        if Documents.capabilities()['pdfium']:
            from test_pack_index_sources import pdf_pages
            from factory_desktop.services.pack_payloads import index_objects

            pdf_path = self.root / 'schematic.pdf'
            pdf_path.write_bytes(pdf_pages(['PageOne Relay K11 EmergencyStop', 'PageTwo Motor M5']))
            rev = Documents(self.library).import_pdf(
                pdf_path, display_name='Synthetic Schematic', project_ids=[self.hmi_id]
            )
            self.pdf_revision_id = rev['revision_id']
            pdf_choice = {'project_pack_id': self.hmi_id, 'revision_id': self.pdf_revision_id, 'pages': [0, 1]}
            selection.append(pdf_choice)
            objects.extend(index_objects(self.library, [pdf_choice], self.root))

        self.manifest = pack_index.build_index(self.library, selection, objects)
        pack_index.activate_index(self.library, self.manifest['index_id'])

        # Workspace with config/engineering_library.json pointing to the synthetic library.
        self.workspace = self.root / 'workspace'
        (self.workspace / 'config').mkdir(parents=True)
        (self.workspace / 'config' / 'engineering_library.json').write_text(
            json.dumps({'root': str(self.library.root), 'schema': 'factory-engineering-library-settings-v1'}),
            encoding='utf-8',
        )

        self.service = mcp_server.FactoryExporterService(
            mcp_server.LibraryResolver(workspace_path=self.workspace)
        )
        self.server = mcp_server.McpStdioServer(self.service)

    def _call_tool(self, name: str, arguments: dict | None = None) -> tuple[bool, dict]:
        response = self.server.handle_message({
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments or {}},
        })
        assert response is not None
        result = response['result']
        return bool(result['isError']), json.loads(result['content'][0]['text'])

    def test_status_catalog_search_browse_object_and_siemens_finder(self) -> None:
        before = {
            p.relative_to(self.library.root).as_posix(): p.read_bytes()
            for p in self.library.root.rglob('*')
            if p.is_file()
        }

        is_err, status = self._call_tool('get_library_status')
        self.assertFalse(is_err)
        self.assertTrue(status['read_only'])
        self.assertEqual(status['resolution_source'], 'cli_workspace')
        self.assertEqual(status['counts']['projects'], 2)
        self.assertEqual(status['counts']['systems'], 1)
        self.assertEqual(status['active_index']['index_id'], self.manifest['index_id'])
        self.assertEqual(status['active_index']['kind_counts']['XML'], 3)

        is_err, systems = self._call_tool('list_catalog', {'entity': 'systems', 'name_filter': 'alpha'})
        self.assertFalse(is_err)
        self.assertEqual(systems['total'], 1)
        self.assertEqual(systems['items'][0]['system_id'], self.system_id)

        is_err, projects = self._call_tool('list_catalog', {'entity': 'projects', 'system_id': self.system_id})
        self.assertFalse(is_err)
        self.assertEqual(projects['total'], 2)

        is_err, versions = self._call_tool('list_catalog', {'entity': 'versions', 'project_pack_id': self.plc_id})
        self.assertFalse(is_err)
        self.assertEqual(versions['items'][0]['version_id'], self.plc_ver)

        # System-scoped search must span PLC XML, HMI XML, and project-linked PDF pages.
        is_err, search = self._call_tool('search_index', {
            'query': 'EmergencyStop',
            'system_id': self.system_id,
        })
        self.assertFalse(is_err)
        self.assertGreaterEqual(search['total'], 2)
        fb_hits = [h for h in search['hits'] if h['object_id'] == 'raw/o_fb42/native.xml']
        self.assertEqual(len(fb_hits), 1)
        self.assertEqual(fb_hits[0]['xml_summary']['siemens_type'], 'SW.Blocks.FB')
        self.assertEqual(fb_hits[0]['xml_summary']['siemens_name'], 'ConveyorControl')
        self.assertEqual(fb_hits[0]['xml_summary']['siemens_number'], '42')
        self.assertEqual(fb_hits[0]['xml_summary']['programming_language'], 'SCL')
        self.assertIn('[[EmergencyStop]]', fb_hits[0]['snippet'])

        # Browse overview with limit=0.
        is_err, overview = self._call_tool('browse_index', {'limit': 0})
        self.assertFalse(is_err)
        self.assertEqual(overview['objects'], [])
        self.assertGreaterEqual(overview['total'], 3)

        # get_index_object in grep mode and slice mode.
        is_err, grepped = self._call_tool('get_index_object', {
            'object_id': 'raw/o_fb42/native.xml',
            'project_pack_id': self.plc_id,
            'version_id': self.plc_ver,
            'grep': 'MainDriveFault',
            'context_lines': 1,
        })
        self.assertFalse(is_err)
        self.assertEqual(grepped['mode'], 'grep')
        self.assertEqual(grepped['match_line_count'], 1)
        self.assertIn('MainDriveFault', grepped['hunks'][0]['text'])

        is_err, sliced = self._call_tool('get_index_object', {
            'object_id': 'raw/o_tag1/native.xml',
            'project_pack_id': self.plc_id,
            'version_id': self.plc_ver,
            'start_char': 0,
            'max_chars': 120,
        })
        self.assertFalse(is_err)
        self.assertEqual(sliced['mode'], 'slice')
        self.assertTrue(sliced['has_more'])
        self.assertEqual(sliced['xml_summary']['logical_address'], '%I0.1')

        # find_siemens_objects handles shorthands, prefix, and middle-substring names.
        is_err, blocks = self._call_tool('find_siemens_objects', {
            'siemens_type': 'fb',
            'name_filter': 'Conveyor',
            'system_id': self.system_id,
        })
        self.assertFalse(is_err)
        self.assertEqual(blocks['returned'], 1)
        self.assertEqual(blocks['items'][0]['siemens_name'], 'ConveyorControl')

        is_err, middle = self._call_tool('find_siemens_objects', {
            'siemens_type': 'fb',
            'name_filter': 'Control',
            'system_id': self.system_id,
        })
        self.assertFalse(is_err)
        self.assertEqual(middle['returned'], 1)
        self.assertEqual(middle['items'][0]['siemens_name'], 'ConveyorControl')

        is_err, prefixed = self._call_tool('search_index', {
            'query': 'Conveyor',
            'prefix_match': True,
            'system_id': self.system_id,
        })
        self.assertFalse(is_err)
        self.assertGreaterEqual(prefixed['total'], 1)

        is_err, screens = self._call_tool('find_siemens_objects', {'siemens_type': 'screens'})
        self.assertFalse(is_err)
        self.assertEqual(screens['returned'], 1)
        self.assertEqual(screens['items'][0]['siemens_name'], 'AlarmOverview')

        if self.pdf_revision_id is not None:
            is_err, docs = self._call_tool('list_catalog', {'entity': 'documents'})
            self.assertFalse(is_err)
            self.assertEqual(docs['total'], 1)

            is_err, pages = self._call_tool('get_document_pages', {
                'revision_id': self.pdf_revision_id,
                'project_pack_id': self.hmi_id,
                'pages': [1, 2],
            })
            self.assertFalse(is_err)
            self.assertEqual(len(pages['pages']), 2)
            self.assertIn('Relay K11', pages['pages'][0]['text'])
            self.assertIn('Motor M5', pages['pages'][1]['text'])

        # Strict read-only invariant: not a single byte changed in the library.
        after = {
            p.relative_to(self.library.root).as_posix(): p.read_bytes()
            for p in self.library.root.rglob('*')
            if p.is_file()
        }
        self.assertEqual(before, after)

    def test_chat_and_mcp_share_verified_snapshot_coverage_and_source_status(self) -> None:
        """Compare an exact partial snapshot across index browsing, MCP, and Chat."""
        from coordinator.ai_pack import export_ai_pack
        from test_ai_pack import synthetic_index_version

        tag_old = 'raw/RetainedEmergencyStop.xml'
        tag_current = 'raw/CurrentEmergencyStop.xml'
        starter_old = 'old/STARTER_SUMMARY.json'
        starter_current = 'new/STARTER_SUMMARY.json'
        prior, old_objects = synthetic_index_version(self.library, self.plc_id, [
            (tag_old, 'XML', self.tag_xml.replace(b'EmergencyStop_OK', b'RetainedEmergencyStop')),
            (starter_old, 'JSON', '{"schema":"factory-starter-summary-v1","devices_total":3}'),
        ])
        first = pack_index.build_index(self.library, [prior], old_objects)
        current, current_objects = synthetic_index_version(self.library, self.plc_id, [
            (tag_current, 'XML', self.tag_xml.replace(b'EmergencyStop_OK', b'CurrentEmergencyStop')),
            (starter_current, 'JSON', '{"schema":"factory-starter-summary-v1","devices_total":1}'),
            ('raw/skipped.xml', 'XML', b'\xff\x00'),
        ], exported_at='2026-01-02T00:00:00Z', completeness='PARTIAL')
        selections = [current]
        if self.pdf_revision_id:
            # One selected page is deliberately absent from the source iterator.
            selections.append({'project_pack_id': self.hmi_id, 'revision_id': self.pdf_revision_id, 'pages': [0]})
        manifest = pack_index.build_index(self.library, selections, current_objects, first['index_id'])
        index_id = manifest['index_id']
        self.assertTrue(pack_index.verify_index(self.library, index_id))
        expected = {
            'coverage_status': 'GAPS_PRESENT',
            'retained_missing': 2,
            'skipped_objects_count': 1,
            'document_gaps_count': int(bool(self.pdf_revision_id)),
        }
        scope = {'index_id': index_id, 'project_pack_id': self.plc_id}
        gui = pack_index.browse_index(self.library, **scope)
        by_id = {obj['object_id']: obj for obj in gui['objects']}
        self.assertEqual(by_id[tag_old]['source_status'], 'MISSING_NOT_DELETED')
        self.assertEqual(by_id[tag_current]['source_status'], 'AVAILABLE')

        responses = [
            (self.service.search_index(dict(scope, query='PlcTag')), 'hits', (tag_old, tag_current)),
            (self.service.find_siemens_objects(dict(scope, siemens_type='plc_tags')), 'items', (tag_old, tag_current)),
            (self.service.find_siemens_objects(dict(scope, siemens_type='starter')), 'items', (starter_old, starter_current)),
            (self.service.browse_index(scope), 'objects', (tag_old, tag_current, starter_old, starter_current)),
        ]
        for response, key, member_ids in responses:
            with self.subTest(key=key, members=member_ids):
                self.assertEqual(response['index_coverage'], expected)
                hits = {item['object_id']: item for item in response[key]}
                for member in member_ids:
                    self.assertEqual(hits[member]['source_status'], by_id[member]['source_status'])
                    self.assertEqual(hits[member]['dependency_status'], by_id[member]['dependency_status'])

        empty = self.service.search_index(dict(scope, query='---'))
        self.assertEqual(empty['hits'], [])
        self.assertEqual(empty['index_coverage'], expected)
        for obj in (by_id[tag_old], by_id[tag_current]):
            response = self.service.get_index_object(dict(scope, version_id=obj['version_id'], object_id=obj['object_id']))
            self.assertEqual(response['source_status'], obj['source_status'])
            self.assertEqual(response['index_coverage'], expected)

        chat_dir = self.root / 'chat'
        summary = export_ai_pack(self.library, chat_dir, index_id=index_id, projects=[self.plc_id], mode='full')
        prompt = (chat_dir / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').read_text(encoding='utf-8')
        tags = (chat_dir / '02_ТЕГИ_И_СИМВОЛЫ.md').read_text(encoding='utf-8')
        self.assertEqual(summary['coverage_status'], expected['coverage_status'])
        self.assertEqual(summary['retained_missing_count'], expected['retained_missing'])
        self.assertEqual(summary['document_gaps_count'], expected['document_gaps_count'])
        self.assertIn('GAPS_PRESENT', prompt)
        self.assertIn('MISSING_NOT_DELETED', prompt)
        self.assertIn(tag_old, prompt)
        self.assertIn('CurrentEmergencyStop', tags)
        self.assertNotIn('RetainedEmergencyStop', tags)

    def test_mcp_protocol_lifecycle_and_error_handling(self) -> None:
        init = self.server.handle_message({
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'initialize',
            'params': {'protocolVersion': '2025-06-18', 'capabilities': {}},
        })
        assert init is not None
        self.assertEqual(init['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(init['result']['serverInfo']['name'], mcp_server.SERVER_NAME)

        # Notifications produce no reply.
        self.assertIsNone(self.server.handle_message({
            'jsonrpc': '2.0',
            'method': 'notifications/initialized',
        }))

        tools = self.server.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        assert tools is not None
        names = {t['name'] for t in tools['result']['tools']}
        self.assertEqual(names, {
            'get_library_status',
            'list_catalog',
            'search_index',
            'browse_index',
            'get_index_object',
            'find_siemens_objects',
            'get_document_pages',
            'trace_signal',
        })

        # Missing object returns tool error rather than crashing the server.
        is_err, err = self._call_tool('get_index_object', {
            'object_id': 'nonexistent',
            'project_pack_id': self.plc_id,
            'version_id': self.plc_ver,
        })
        self.assertTrue(is_err)
        self.assertIn('INDEX_OBJECT_NOT_FOUND', err['error'])

    def test_stdio_framing_ndjson_and_content_length_and_subprocess(self) -> None:
        # In-memory NDJSON + Content-Length round-trip.
        ndjson_in = io.BytesIO(
            b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
            b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        )
        ndjson_out = io.BytesIO()
        self.assertEqual(self.server.serve(ndjson_in, ndjson_out), 0)
        lines = [ln for ln in ndjson_out.getvalue().splitlines() if ln]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {'jsonrpc': '2.0', 'id': 1, 'result': {}})

        body = b'{"jsonrpc":"2.0","id":9,"method":"ping"}'
        framed_in = io.BytesIO(f'Content-Length: {len(body)}\r\n\r\n'.encode('ascii') + body)
        framed_out = io.BytesIO()
        self.assertEqual(self.server.serve(framed_in, framed_out), 0)
        self.assertTrue(framed_out.getvalue().startswith(b'Content-Length: '))
        self.assertIn(b'"id":9', framed_out.getvalue())

        # Real subprocess launch via direct script path (as configured in mcp_config.json).
        script = Path(mcp_server.__file__).resolve()
        request_stream = (
            json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}})
            + '\n'
            + json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
            + '\n'
            + json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'get_library_status', 'arguments': {}}})
            + '\n'
        ).encode('utf-8')
        proc = subprocess.run(
            [sys.executable, '-B', str(script), '--workspace', str(self.workspace)],
            input=request_stream,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', 'replace'))
        replies = [json.loads(line) for line in proc.stdout.decode('utf-8').splitlines() if line.strip()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]['id'], 1)
        payload = json.loads(replies[1]['result']['content'][0]['text'])
        self.assertEqual(payload['active_index']['index_id'], self.manifest['index_id'])


if __name__ == '__main__':
    unittest.main()
