"""Versioned XML invocation evidence and instrumentation of derived workers.

The pinned Siemens/C3 sources are inputs only. This transform adds an append-only
invocation journal to the separately built direct worker, never to old results.
"""
import hashlib
import json

JOURNAL = 'xml_export_attempts.jsonl'
SCOPE = 'XML_EXPORT_ATTEMPTS'
OUTCOMES = frozenset({'EXPORTED', 'EXPORT_FAILED', 'UNSUPPORTED', 'PROTECTED'})


def read_attempts(data, closure=None):
    """Validate ordered invocation pairs, optionally binding a native closure.

    In-progress observations may end with a START or an incomplete last line.
    A supplied closure requires every byte, count and final outcome to agree.
    The result retains logical identities so retries and supplements can merge.
    """
    if closure is not None:
        if (not isinstance(closure,dict) or closure.get('schema') != 'factory-tia-xml-attempt-closure-v1'
                or closure.get('path') != JOURNAL
                or closure.get('sha256') != hashlib.sha256(data).hexdigest()
                or type(closure.get('bytes')) is not int or closure['bytes'] != len(data)
                or type(closure.get('complete')) is not bool):
            raise ValueError('TIA_XML_CLOSURE_BINDING')
    lines = data.decode('utf-8-sig').splitlines(keepends=True)
    starts = {}; finishes = {}; protected = set()
    for line in lines:
        if not line.endswith('\n'):
            if closure is not None: raise ValueError('TIA_XML_INCOMPLETE_LINE')
            break
        row = json.loads(line)
        if not isinstance(row,dict):raise ValueError('TIA_XML_RECORD_TYPE')
        aid, oid = row.get('attempt_id'), row.get('object_id')
        if (row.get('schema') != 'factory-tia-xml-attempt-v1'
                or row.get('operation') != 'XML_EXPORT'
                or type(aid) is not int or aid < 1
                or not isinstance(oid, str) or not oid):
            raise ValueError('TIA_XML_ATTEMPT_IDENTITY')
        identity = (oid, 'XML_EXPORT')
        if row.get('know_how_protected') is True: protected.add(identity)
        event = row.get('event')
        if event == 'START':
            if aid != len(starts)+1 or len(starts) != len(finishes):
                raise ValueError('TIA_XML_START_SEQUENCE')
            starts[aid] = identity
        elif event == 'FINISH':
            if aid not in starts or aid in finishes or starts[aid] != identity or row.get('outcome') not in OUTCOMES:
                raise ValueError('TIA_XML_FINISH_SEQUENCE')
            finishes[aid] = row['outcome']
        else:
            raise ValueError('TIA_XML_EVENT')
    complete = False
    if closure is not None:
        if (any(type(closure.get(key)) is not int for key in ('started','finished'))
                or closure['started'] != len(starts) or closure['finished'] != len(finishes)):
            raise ValueError('TIA_XML_CLOSURE_COUNTS')
        complete = closure['complete'] and len(starts) == len(finishes)
        if closure['complete'] and not complete: raise ValueError('TIA_XML_UNRESOLVED_ATTEMPT')
    succeeded = {starts[aid] for aid, outcome in finishes.items() if outcome == 'EXPORTED'}
    failed = {starts[aid] for aid, outcome in finishes.items() if outcome != 'EXPORTED'}
    return dict(attempted=set(starts.values()), succeeded=succeeded, failed=failed,
                protected=protected, complete=complete)


def instrument_worker(text):
    """Add evidence exactly at XML invocation and close it at native result IO."""
    helper = '''        static int XmlAttemptStarted, XmlAttemptFinished;
        static int XmlAttemptStart(Dictionary<string, object> row)
        {
            int id = ++XmlAttemptStarted;
            Append("xml_export_attempts.jsonl", D("schema", "factory-tia-xml-attempt-v1",
                "event", "START", "attempt_id", id, "object_id", row["object_id"],
                "operation", "XML_EXPORT", "know_how_protected", row["know_how_protected"]));
            return id;
        }
        static void XmlAttemptFinish(int id, Dictionary<string, object> row)
        {
            Append("xml_export_attempts.jsonl", D("schema", "factory-tia-xml-attempt-v1",
                "event", "FINISH", "attempt_id", id, "object_id", row["object_id"],
                "operation", "XML_EXPORT", "know_how_protected", row["know_how_protected"],
                "outcome", row["status"]));
            XmlAttemptFinished++;
        }
        static object XmlAttemptClosure()
        {
            string path = Path.Combine(JobDir, "xml_export_attempts.jsonl");
            if (!File.Exists(path)) File.WriteAllText(path, "", new UTF8Encoding(false));
            return D("schema", "factory-tia-xml-attempt-closure-v1", "path", "xml_export_attempts.jsonl",
                "sha256", HashFile(path), "bytes", new FileInfo(path).Length,
                "started", XmlAttemptStarted, "finished", XmlAttemptFinished,
                "complete", !Fatal && XmlAttemptStarted == XmlAttemptFinished);
        }
'''
    anchors = {
        '        static void TryExport(object obj, Dictionary<string, object> row)':
            helper+'        static void TryExport(object obj, Dictionary<string, object> row)',
        '            try\n            {\n                Begin("EXPORT", path, row);\n                BulkInvoke(selected,obj,args.ToArray());':
            '            int xmlAttempt = 0;\n            try\n            {\n                Begin("EXPORT", path, row);\n                xmlAttempt = XmlAttemptStart(row);\n                BulkInvoke(selected,obj,args.ToArray());',
        '                Error(e, "NATIVE_EXPORT_FAILED", id, path, Text(row["status"]));\n            }\n        }':
            '                Error(e, "NATIVE_EXPORT_FAILED", id, path, Text(row["status"]));\n            }\n            finally { if (xmlAttempt > 0) XmlAttemptFinish(xmlAttempt, row); }\n        }',
        '                Atomic("worker_result.json", D("run_state",':
            '                Atomic("worker_result.json", D("xml_export_attempts", XmlAttemptClosure(), "run_state",',
    }
    for before, after in anchors.items():
        if text.count(before) != 1: raise ValueError('TIA_XML_INSTRUMENTATION_ANCHOR')
        text = text.replace(before, after)
    return text
