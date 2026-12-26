"""Syntactic PLC evidence, with exact original line ranges; never a PLC simulator."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import re

from pack_core import stable, text_auto, norm_address, export_file, file_hash

ADDRESS = re.compile(r'(?<![\w#])(?:DB\s*\d+\s*\.\s*DB[XBWD]\s*\d+(?:\.\d+)?|'
                     r'(?:PI[BDW]|PQ[BDW]|PE[BDW]|PA[BDW]|[IQMEAZC][BWD]?|DB[XBWD]|D[IXBWD]+|T)\s*\d+(?:\.\d+)?)(?![\w.])', re.I)
READ_OPS = {"A", "AN", "U", "UN", "O", "ON", "X", "XN", "L", "LC", "FP", "FN"}
WRITE_OPS = {"T", "=", "S", "R", "SD", "SE", "SS", "SP", "SF", "SV", "SA", "SI", "ZV", "ZR", "CU", "CD"}


def commentless(lines):
    """Strip comments without interpreting quoted symbols/string constants as comments."""
    block_comment = False
    for line in lines:
        out, i, quote = [], 0, ""
        while i < len(line):
            pair, ch = line[i:i + 2], line[i]
            if block_comment:
                if pair == "*)":
                    block_comment = False
                    i += 2
                else:
                    i += 1
                continue
            if quote:
                out.append(ch)
                if ch == quote:
                    if i + 1 < len(line) and line[i + 1] == quote:
                        out.append(ch)
                        i += 1
                    else:
                        quote = ""
                i += 1
                continue
            if pair == "//":
                break
            if pair == "(*":
                block_comment = True
                i += 2
                continue
            if ch in "\"'":
                quote = ch
            out.append(ch)
            i += 1
        yield "".join(out)


def network_ranges(text):
    lines = text.splitlines()
    code = list(commentless(lines))
    starts = [i for i, s in enumerate(code) if s.strip().upper() == "NETWORK"]
    if not starts:
        return [(0, "", 1, len(lines), text)]
    result = []
    for n, start in enumerate(starts, 1):
        end = starts[n] if n < len(starts) else len(lines)
        title = next((m.group(1).strip() for s in code[start:end]
                      if (m := re.match(r"^\s*TITLE\s*=\s*(.*)$", s, re.I))), "")
        result.append((n, title, start + 1, end, "\n".join(lines[start:end])))
    return result


def interface(text):
    result, direction = {}, ""
    for line in commentless(text.splitlines()):
        t = line.strip().upper()
        if t in ("VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT"):
            direction = {"VAR_INPUT": "READ", "VAR_OUTPUT": "WRITE", "VAR_IN_OUT": "READ_WRITE"}[t]
        elif t.startswith("END_VAR"):
            direction = ""
        elif direction:
            m = re.match(r'\s*(?:"([^"\n]+)"|([\w]+))\s*:', line)
            if m:
                result[(m.group(1) or m.group(2)).casefold()] = direction
    return result


def source_references(operand, symbols, open_db):
    # Quoted symbols may be DB names; an unknown field's offset is never inferred.
    refs, scrubbed = [], operand
    for m in re.finditer(r'"([^"\r\n]+)"(?:\.([\w.]+))?', operand):
        name, suffix = m.group(1), m.group(2)
        address = symbols.get(name)
        if suffix:
            address = address + "." + suffix if address else '"' + name + '".' + suffix
        refs.append((norm_address(address) if address else '"' + name + '"', "RESOLVED" if address else "SYMBOL_UNRESOLVED"))
        scrubbed = scrubbed.replace(m.group(0), " " * len(m.group(0)))
    # Literals and pointer constants must not create direct read/write edges.
    if re.search(r"P#|\[|AR[12]", scrubbed, re.I):
        return [(operand.strip().rstrip(";,"), "INDIRECT_UNRESOLVED")]
    scrubbed = re.sub(r"'([^']|'')*'", "", scrubbed)
    for m in ADDRESS.finditer(scrubbed):
        address = norm_address(m.group(0))
        quality = "RESOLVED"
        if re.match(r"^DB[XBWD]\d", address):
            if open_db:
                address = open_db + "." + address
            else:
                quality = "DB_CONTEXT_UNRESOLVED"
        if re.match(r"^DI[XBWD]?\d", address):
            quality = "INSTANCE_CONTEXT_UNRESOLVED"
        refs.append((address, quality))
    for m in re.finditer(r"#[\w.]+", scrubbed):
        refs.append((m.group(0), "LOCAL_VARIABLE"))
    return list(dict.fromkeys(refs))


def build_evidence(model):
    networks, calls, xrefs, symbols, evidence, transfers = [], [], [], [], [], []
    nodes, edges = {}, {}
    texts, interfaces, block_targets = {}, {}, {}
    sym_maps = {}
    def node(entity_id, kind, label, cid="", pid="", attributes=None):
        nodes.setdefault(entity_id, dict(id=entity_id, kind=kind, label=label, component_id=cid,
                                         program_instance_id=pid, attributes=attributes or {}))
        return entity_id
    def edge(src, rel, dst, ev="", confidence="VERIFIED", cid="", other=""):
        eid = stable("edge", src, rel, dst, ev)
        edges[eid] = dict(id=eid, src=src, rel=rel, dst=dst, evidence_id=ev, confidence=confidence,
                          component_id=cid, target_component_id=other or cid)
    def fragment(entity, source_key, first, last):
        ev = stable("evidence", model.asset, model.revision, entity, source_key, first, last)
        evidence.append(dict(evidence_id=ev, entity_id=entity, source_key=source_key, line_start=first,
                             line_end=last, source_sha256=model.files[source_key]["sha256"]))
        return ev
    for cid, c in model.components.items():
        node(cid, "COMPONENT", c["display_name"], cid)
    for pid, p in model.programs.items():
        cid = p["component_id"]
        node(pid, "PROGRAM", p["program_name"], cid, pid)
        edge(cid, "CONTAINS", pid, cid=cid)
        symbol_values = defaultdict(set)
        for s in p["_symbols"]:
            symbol_values[s["symbol"]].add(s["address_norm"])
        sym_maps[pid] = {k: next(iter(v)) for k, v in symbol_values.items() if len(v) == 1}
        for k, v in symbol_values.items():
            if len(v) > 1:
                model.gap("SYMBOL_ADDRESS_CONFLICT", p["project_key"], pid, k)
        if p["identity_status"] != "PROVEN":
            continue
        for s in p["_symbols"]:
            sid = stable("symbol", pid, s["symbol"], s["address_norm"])
            ev = fragment(sid, p["symbol_source_key"], s["line"], s["line"])
            symbols.append(dict(s, symbol_id=sid, component_id=cid, program_instance_id=pid, evidence_id=ev))
            node(sid, "SYMBOL", s["symbol"], cid, pid)
            edge(pid, "DECLARES", sid, ev, cid=cid)
    # Resolve targets only after the complete block inventory has been collected.
    for b in model.blocks:
        bid, pid, cid = b["block_instance_id"], b["program_instance_id"], b["component_id"]
        node(bid, "BLOCK", b["block"], cid, pid, {"classification": b["classification"]})
        edge(pid, "CONTAINS", bid, cid=cid)
        if b["identity_status"] == "PROVEN":
            block_targets[(pid, b["block"])] = bid
        if b["physical_reliable"] == "True":
            texts[bid] = text_auto(Path(b["_source_path"]))[0]
            interfaces[bid] = interface(texts[bid])
    for b in model.blocks:
        bid, pid, cid = b["block_instance_id"], b["program_instance_id"], b["component_id"]
        if bid not in texts:
            continue
        text, smap = texts[bid], sym_maps.get(pid, {})
        for number, title, first, last, net_text in network_ranges(text):
            nid = stable("network", bid, number)
            ev = fragment(nid, b["source_key"], first, last)
            networks.append(dict(network_id=nid, block_instance_id=bid, component_id=cid, program_instance_id=pid,
                                 block=b["block"], network=number, title=title, text=net_text,
                                 line_start=first, line_end=last, evidence_id=ev))
            node(nid, "NETWORK", b["block"] + " NW" + str(number), cid, pid)
            edge(bid, "CONTAINS", nid, ev, cid=cid)
            active_db, active_call, in_body = None, None, number > 0
            for line_no, code in enumerate(commentless(net_text.splitlines()), first):
                code = code.strip()
                if code.upper() == "BEGIN":
                    in_body = True
                    continue
                if not in_body or not code or code.upper().startswith(("TITLE", "NETWORK", "END_", "VERSION", "AUTHOR", "NAME", "FAMILY")):
                    continue
                label = re.match(r"^\w+:(?!=)\s*(.*)", code)
                if label and not code.startswith(":="):
                    active_db = None
                    code = label.group(1)
                cm = re.match(r'^\s*(CALL|UC|CC)\s+("[^"\r\n]+"|(?:S?FC|S?FB|OB)\s*\d+)', code, re.I)
                if cm:
                    raw_target = cm.group(2)
                    target = smap.get(raw_target.strip('"'), raw_target) if raw_target.startswith('"') else norm_address(raw_target)
                    target_id = block_targets.get((pid, target), "")
                    call_id = stable("call", bid, line_no, target)
                    cev = fragment(call_id, b["source_key"], line_no, line_no)
                    calls.append(dict(call_id=call_id, component_id=cid, program_instance_id=pid, caller_block_instance_id=bid,
                                      caller=b["block"], network=number, call_type=cm.group(1).upper(), target=target,
                                      target_block_instance_id=target_id, line=line_no, evidence_id=cev,
                                      resolution="RESOLVED" if target_id else "TARGET_UNRESOLVED"))
                    target_node = target_id or node(stable("external_call", pid, target), "UNRESOLVED_CALL", target, cid, pid)
                    edge(nid, "CALLS", target_node, cev, cid=cid)
                    active_call, active_db = target_id, None
                    continue
                binding = re.match(r'^(?:"([^"\n]+)"|([\w]+))\s*:=\s*(.*)', code)
                if binding:
                    formal = binding.group(1) or binding.group(2)
                    mode = interfaces.get(active_call, {}).get(formal.casefold(), "UNKNOWN")
                    operand = binding.group(3)
                    reason = "FORMAL_DIRECTION" if mode != "UNKNOWN" else "FORMAL_DIRECTION_UNRESOLVED"
                else:
                    active_call = None
                    if re.match(r"^(CDB|TDB|BE|BEC|BEU)\b", code, re.I):
                        active_db = None
                    op_match = re.match(r"^([A-Za-z]+|=)\s+(.+)", code)
                    if not op_match:
                        continue
                    op, operand = op_match.group(1).upper(), op_match.group(2)
                    if op in ("OPN", "AUF"):
                        db_match = re.match(r"DB\s*(\d+)\b", operand, re.I)
                        active_db = "DB" + db_match.group(1) if db_match else None
                        continue
                    if op.startswith(("J", "SP")) and op not in WRITE_OPS or op in ("CDB", "TDB", "BE", "BEC", "BEU"):
                        active_db = None
                    mode = "READ_WRITE" if op in ("FP", "FN") else "READ" if op in READ_OPS else "WRITE" if op in WRITE_OPS else "UNKNOWN"
                    reason = "DIRECT_OPCODE" if mode != "UNKNOWN" else "OPCODE_UNRESOLVED"
                for reference, resolution in source_references(operand, smap, active_db):
                    final_mode = "UNKNOWN" if resolution in ("INDIRECT_UNRESOLVED", "DB_CONTEXT_UNRESOLVED", "INSTANCE_CONTEXT_UNRESOLVED", "SYMBOL_UNRESOLVED") else mode
                    xid = stable("xref", bid, line_no, reference, final_mode)
                    xev = fragment(xid, b["source_key"], line_no, line_no)
                    xrefs.append(dict(xref_id=xid, component_id=cid, program_instance_id=pid, block_instance_id=bid,
                                      block=b["block"], network=number, reference=reference, access=final_mode,
                                      resolution=resolution, reason=reason, line=line_no, evidence_id=xev))
                    scope = bid if resolution == "LOCAL_VARIABLE" else pid
                    ref_node = node(stable("reference", scope, reference), "REFERENCE", reference, cid, pid)
                    for rel in ({"READ": ("READS",), "WRITE": ("WRITES",), "READ_WRITE": ("READS", "WRITES")}.get(final_mode, ("USES_UNKNOWN",))):
                        edge(nid, rel, ref_node, xev, "VERIFIED" if final_mode != "UNKNOWN" else "UNKNOWN", cid)
    for t in model.transfers:
        project, root = t["_project_key"], Path(t["_root"])
        source = model._program_lookup.get((project, t.get("FromControllerId", ""), t.get("FromProgramInstanceId", "")))
        target = model._program_lookup.get((project, t.get("ToControllerId", ""), t.get("ToProgramInstanceId", "")))
        proof = export_file(root, t.get("EvidenceFile", ""))
        verified = (source and target and source != target and proof and
                    file_hash(proof) == t.get("EvidenceSha256") and t.get("Confidence") == "VERIFIED" and
                    t.get("FromAddress") and t.get("ToAddress") and
                    model.programs[source]["identity_status"] == model.programs[target]["identity_status"] == "PROVEN")
        if not verified:
            model.gap("CROSS_CPU_LINK_UNRESOLVED", project, details=str({k: v for k, v in t.items() if not k.startswith("_")}))
            continue
        src_cid, dst_cid = model.programs[source]["component_id"], model.programs[target]["component_id"]
        if src_cid == dst_cid:
            model.gap("CROSS_CPU_SAME_COMPONENT", project, details=source)
            continue
        proof_key = project + "/" + proof.relative_to(root).as_posix()
        if proof_key not in model.files:
            raise ValueError("Cross-CPU evidence must be captured before revision identity: " + proof_key)
        src_addr, dst_addr = norm_address(t["FromAddress"]), norm_address(t["ToAddress"])
        tid = stable("transfer", source, src_addr, target, dst_addr)
        ev = fragment(tid, proof_key, 1, len(text_auto(proof)[0].splitlines()))
        transfers.append(dict(transfer_id=tid, source_component_id=src_cid, target_component_id=dst_cid,
                              source_program_instance_id=source, target_program_instance_id=target,
                              source_address=src_addr, target_address=dst_addr, confidence="VERIFIED", evidence_id=ev))
        src = node(stable("reference", source, src_addr), "REFERENCE", src_addr, src_cid, source)
        dst = node(stable("reference", target, dst_addr), "REFERENCE", dst_addr, dst_cid, target)
        edge(src, "CPU_TRANSFER", dst, ev, "VERIFIED", src_cid, dst_cid)
    if len([c for c in model.components.values() if c["kind"] == "plc_controller"]) > 1 and not transfers:
        model.gap("CROSS_CPU_MAPPING_NOT_SUPPLIED", details="No transfer inferred from matching addresses or block names.")
    unknown_count = sum(x["access"] == "UNKNOWN" for x in xrefs)
    if unknown_count:
        model.gap("XREF_SEMANTICS_PARTIAL", details=str(unknown_count) + " operands have UNKNOWN access/context.")
    return dict(networks=networks, calls=calls, xrefs=xrefs, symbols=symbols, evidence=evidence,
                graph_nodes=list(nodes.values()), graph_edges=list(edges.values()), cross_cpu_links=transfers)
