#!/usr/bin/env python3
"""
build_workflows.py — generates all n8n workflow JSON files into workflows/.

Run:  python3 tools/build_workflows.py

Design decisions (see docs/WORKFLOWS.md for the full node-by-node guide):
  * Workflows are split into tiny, single-purpose modules so any module can be
    replaced or re-run without touching the rest of the pipeline.
  * Worker scripts run via the Execute Command node (they do all heavy lifting:
    APIs, LLM, ffmpeg). n8n Code nodes only reshape JSON (no network in the
    sandbox) and exchange files with the worker via base64.
  * Workflow ids are deterministic (yt-*) so Execute Sub-workflow references
    survive import. If an id collides, re-import and update the references.
  * The Gmail Trigger polls the bot inbox; replies resume the pipeline
    automatically (no fragile long-running Wait webhook).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "workflows"
OUT.mkdir(parents=True, exist_ok=True)

TZ = "Asia/Kolkata"

# ─────────────────────────── helpers ───────────────────────────

def node(name, ntype, version, params, pos, creds=None, retry=None,
         on_error=None):
    n = {
        "parameters": params,
        "id": f"n-{name.lower().replace(' ', '-')}",
        "name": name,
        "type": ntype,
        "typeVersion": version,
        "position": pos,
    }
    if creds:
        n["credentials"] = creds
    if retry:
        n["retryOnFail"] = True
        n["maxTries"] = retry
        n["waitBetweenTries"] = 60000
    if on_error:
        n["onError"] = on_error
    return n


def workflow(name, wid, nodes, conns, extra_settings=None):
    settings = {"executionOrder": "v1", "timezone": TZ}
    if extra_settings:
        settings.update(extra_settings)
    return {
        "name": name,
        "nodes": nodes,
        "connections": conns,
        "settings": settings,
        "pinData": {},
        "meta": {"templateCredsSetupCompleted": True},
        "id": wid,
        "tags": [],
    }


def conn(src, dst, from_index=0):
    """Connection from src node output 0 to dst node input 0."""
    return {
        src: {
            "main": [[{
                "node": dst,
                "type": "main",
                "index": from_index,
            }]],
        }
    }


def chain(nodes_list):
    """[{src,dst},...] -> connections dict (single main->main edges)."""
    c = {}
    for s, d in nodes_list:
        c[s] = {"main": [[{"node": d, "type": "main", "index": 0}]]}
    return c


def merge_conns(*conns):
    out = {}
    for c in conns:
        for k, v in c.items():
            out.setdefault(k, {"main": []})
            out[k]["main"].extend(v["main"])
    return out


# Gmail credential placeholder — user must pick their account in the UI
GMAIL_CRED = {"gmailOAuth2": {"id": "", "name": "Gmail account"}}
YT_CRED = {"youTubeOAuth2Api": {"id": "", "name": "YouTube account"}}

# ─────────────────────────── 01 Scheduler ───────────────────────────

def wf_scheduler():
    nodes = [
        node("Twice Daily", "n8n-nodes-base.scheduleTrigger", 1.2,
             {"rule": {"interval": [{"field": "cronExpression",
                                     "expression": "0 7,19 * * *"}]}},
             [0, 0]),
        node("Send Topic Request Email", "n8n-nodes-base.gmail", 2.2,
             {
                 "resource": "message",
                 "operation": "send",
                 "sendTo": "={{ $env.EMAIL_TO }}",
                 "subject": "={{ $env.EMAIL_TOPIC_SUBJECT }}",
                 "emailType": "text",
                 "message": (
                     "Hi!\n\n"
                     "Time for today's YouTube Short. Please reply to this email "
                     "with the topic in this exact format:\n\n"
                     "Topic:\n<your topic>\n\n"
                     "Reference Short (Optional):\n<url>\n\n"
                     "Additional Notes (Optional):\n<any notes>\n\n"
                     "Your reply will be picked up automatically and a brand-new "
                     "original Short will be researched, scripted, voiced, edited "
                     "and uploaded. You'll get a confirmation email when it's live.\n"
                 ),
                 "options": {"appendAttribution": False,
                             "senderName": "={{ $env.EMAIL_TOPIC_SENDER_NAME }}"},
             },
             [200, 0],
             creds=GMAIL_CRED, retry=3),
    ]
    return workflow("YT — 01 Daily Scheduler", "yt-scheduler", nodes,
                    chain([("Twice Daily", "Send Topic Request Email")]))


# ─────────────────────────── 02 Gmail Intake ───────────────────────────

INTAKE_PARSE_CODE = r"""
// Parse the reply email into {topic, reference_url, notes} + build request.json
const item = $input.first().json;
const msgId = item.id || item.messageId || '';
const threadId = item.threadId || '';

// Get the body text (Gmail Get with simple=false gives .text)
let body = item.text || item.textAsHtml || item.snippet || '';
body = body
  .replace(/<br\s*\/?>/gi, '\n')
  .replace(/<\/p>/gi, '\n')
  .replace(/<[^>]+>/g, ' ')
  .replace(/&nbsp;/g, ' ')
  .replace(/&amp;/g, '&')
  .replace(/&lt;/g, '<')
  .replace(/&gt;/g, '>')
  .replace(/&quot;/g, '"')
  .replace(/&#39;/g, "'")
  .replace(/\r/g, '\n')
  .replace(/\n{3,}/g, '\n\n');

// Drop quoted reply history ("On ... wrote:" / ">" lines)
body = body.replace(/On\s+.+?wrote:\s*[\s\S]*$/i, ' ')
           .replace(/^>.*$/gm, ' ')
           .replace(/From:\s*[\s\S]*$/i, ' ');

// Section parser: "Topic:" / "Reference Short:" / "Additional Notes:"
const sections = [];
const lines = body.split('\n').map(l => l.trim()).filter(Boolean);
let current = null;
for (const line of lines) {
  const m = line.match(/^(Topic|Reference Short|Additional Notes)\s*:?\s*(.*)$/i);
  if (m) {
    current = { key: m[1].toLowerCase().replace(/[^a-z]/g, ''), text: m[2].trim() };
    sections.push(current);
  } else if (current) {
    current.text += ' ' + line;
  }
}
let topic = '', reference = '', notes = '';
for (const s of sections) {
  if (s.key === 'topic') topic = s.text;
  else if (s.key === 'referenceshort') reference = s.text;
  else if (s.key === 'additionalnotes') notes = s.text;
}
if (!topic && lines.length) topic = lines[0]; // fallback: first line

const urlMatch = reference.match(/https?:\/\/[^\s]+/i);
const referenceUrl = urlMatch ? urlMatch[0] : reference;

const requestId = 'run-' + Date.now() + '-' + Math.floor(1000 + Math.random() * 9000);
const request = {
  request_id: requestId,
  topic: topic.trim(),
  reference_url: referenceUrl || '',
  notes: notes.trim(),
  source_email: (item.from && item.from.text) ? item.from.text : '',
  msg_id: msgId,
  thread_id: threadId,
  received_at: new Date().toISOString(),
};

const missing = !request.topic;
const runId = requestId;
const runDir = $env.RUNS_DIR + '/' + runId;
return [{
  json: {
    ...request,
    request_b64: Buffer.from(JSON.stringify(request)).toString('base64'),
    msg_id: msgId,
    run_id: runId,
    run_dir: runDir,
    skip: missing ? true : undefined,
    skip_reason: missing ? 'No topic found in email body' : undefined,
  },
}];
"""


def wf_intake():
    trigger = node("Gmail Trigger (reply watcher)", "n8n-nodes-base.gmailTrigger", 1.4,
                   {
                       "authentication": "oAuth2",
                       "event": "messageReceived",
                       "simple": True,
                       "maxResults": 5,
                       "pollTimes": {"mode": "custom",
                                     "item": [{"cronExpression": "*/1 * * * *"}]},
                       "filters": {
                           "includeSpamTrash": False,
                           "includeDrafts": False,
                           "q": '=from:{{ $env.EMAIL_TO }} AND (subject:"Topic" OR subject:"Short")',
                           "readStatus": "unread",
                       },
                   },
                   [0, 0], creds=GMAIL_CRED)
    get_email = node("Get Full Email", "n8n-nodes-base.gmail", 2.2,
                     {"resource": "message", "operation": "get",
                      "messageId": "={{ $json.id }}", "simple": False},
                     [200, 0], creds=GMAIL_CRED, retry=3)
    parse = node("Parse Topic / Reference / Notes", "n8n-nodes-base.code", 2,
                 {"mode": "runOnceForAllItems", "language": "javaScript",
                  "jsCode": INTAKE_PARSE_CODE},
                 [400, 0])
    check_seen = node("Check Email Already Processed", "n8n-nodes-base.executeCommand", 1,
                      {"executeOnce": True,
                       "command": ("python3 /data/worker/dedupe.py is-seen-msg "
                                   "--msg-id '{{ $json.msg_id }}'")},
                      [600, 0], retry=3)
    if_seen = node("Already Seen?", "n8n-nodes-base.if", 2,
                   {"conditions": {
                       "options": {"caseSensitive": True, "typeValidation": "loose",
                                   "version": 2},
                       "conditions": [{
                           "id": "seen-check",
                           "leftValue": "={{ $json.exitCode }}",
                           "rightValue": "1",
                           "operator": {"type": "number", "operation": "equals"},
                       }],
                   }},
                   [800, 0])
    stop_seen = node("Stop (already processed)", "n8n-nodes-base.noOp", 1, {}, [1000, -120])
    write_request = node("Write request.json", "n8n-nodes-base.executeCommand", 1,
                         {"executeOnce": True,
                          "command": ("mkdir -p {{ $json.run_dir }} && "
                                      "echo '{{ $json.request_b64 }}' | base64 -d > "
                                      "{{ $json.run_dir }}/request.json && echo WRITTEN")},
                         [1000, 120], retry=3)
    mark_msg = node("Mark Email Processed", "n8n-nodes-base.executeCommand", 1,
                    {"executeOnce": True,
                     "command": ("python3 /data/worker/dedupe.py mark-msg "
                                 "--msg-id '{{ $json.msg_id }}' "
                                 "--request-id '{{ $json.request_id }}'")},
                    [1200, 120], retry=3)
    call_orch = node("Run Orchestrator", "n8n-nodes-base.executeWorkflow", 1,
                     {"source": "database", "workflowId": "yt-orchestrator",
                      "mode": "once", "options": {"waitForSubWorkflow": True}},
                     [1400, 120])

    nodes = [trigger, get_email, parse, check_seen, if_seen, stop_seen,
             write_request, mark_msg, call_orch]
    conns = merge_conns(
        chain([("Gmail Trigger (reply watcher)", "Get Full Email"),
               ("Get Full Email", "Parse Topic / Reference / Notes"),
               ("Parse Topic / Reference / Notes", "Check Email Already Processed"),
               ("Check Email Already Processed", "Already Seen?")]),
        {
            "Already Seen?": {
                "main": [
                    [{"node": "Stop (already processed)", "type": "main", "index": 0}],
                    [{"node": "Write request.json", "type": "main", "index": 0}],
                ]
            },
            "Write request.json": {"main": [[{"node": "Mark Email Processed",
                                              "type": "main", "index": 0}]]},
            "Mark Email Processed": {"main": [[{"node": "Run Orchestrator",
                                                "type": "main", "index": 0}]]},
        },
    )
    return workflow("YT — 02 Gmail Intake", "yt-gmail-intake", nodes, conns)


# ─────────────────────────── 03 Orchestrator ───────────────────────────

ORCH_PREPARE_CODE = r"""
// Prepare run dir + write request.json via Execute Command
const item = $input.first().json;
const runId = item.request_id || ('run-' + Date.now());
const runDir = $env.RUNS_DIR + '/' + runId;
let request = {
  request_id: runId,
  topic: item.topic || '',
  reference_url: item.reference_url || '',
  notes: item.notes || '',
  source_email: item.source_email || '',
  received_at: item.received_at || new Date().toISOString(),
};
const requestB64 = Buffer.from(JSON.stringify(request)).toString('base64');
return [{
  json: { ...item, run_id: runId, run_dir: runDir, request_b64: requestB64 },
}];
"""

READ_FILE_B64_CODE = r"""
// stdout of the previous Execute Command holds base64 JSON -> decode into json
const out = $input.first().json.stdout || '';
try {
  const decoded = JSON.parse(Buffer.from(out, 'base64').toString('utf-8'));
  return [{ json: { ...$input.first().json, decoded } }];
} catch (e) {
  return [{ json: { ...$input.first().json, decoded: { error: e.message, raw: out.slice(0, 200) } } }];
}
"""

ATTACH_CONTEXT_CODE = r"""
// Re-attach the run context (run_dir, run_id, topic…) to the module output,
// because Execute Command replaces the item. This keeps the chain alive.
const ctx = $('When Executed by Another Workflow').first().json;
const cur = $input.first().json;
return [{ json: { ...ctx, ...cur } }];
"""

DECODE_CAPTIONS_CODE = r"""
// Decode captions.json and flatten it so the Upload module can read
// title/description/tags directly from $json.
const cur = $input.first().json;
let dec = {};
try {
  dec = JSON.parse(Buffer.from(cur.stdout || '', 'base64').toString('utf-8'));
} catch (e) {
  dec = { error: e.message };
}
return [{
  json: {
    ...cur,
    ...dec,
    tags_csv: dec.tags || '',
    privacy_status: $env.YOUTUBE_UPLOAD_PRIVACY || 'unlisted',
  },
}];
"""

COMPOSE_EMAIL_CODE = r"""
// Compose the completion email from report.json (already decoded)
const d = $input.first().json.decoded || {};
const warnings = (d.warnings || []).length
  ? (d.warnings || []).map(w => '  ⚠ ' + w).join('\n')
  : '  ✔ none';
const errors = (d.errors || []).length
  ? (d.errors || []).map(e => '  ✖ ' + e).join('\n')
  : '  ✔ none';
const body = [
  '🎬 Short ' + (d.ok ? 'published' : 'processing finished') + '!',
  '',
  'Title: ' + (d.title || '—'),
  'Link: ' + (d.video_url || '— (see report.json)'),
  'Uploaded: ' + (d.uploaded_at || '—') + '  (privacy: ' + (d.privacy || 'unlisted') + ')',
  'Duration: ' + (d.duration_s ? d.duration_s + 's' : '—'),
  'Hashtags: ' + (d.hashtags || []).join(' '),
  '',
  'Description:',
  (d.description || '—').slice(0, 500),
  '',
  'Warnings:',
  warnings,
  '',
  'Errors:',
  errors,
].join('\n');
return [{
  json: {
    ...$input.first().json,
    email_to: $env.EMAIL_TO,
    email_subject: '✅ YouTube Short published: ' + (d.title || '').slice(0, 80),
    email_body: body,
  },
}];
"""

MODULES = [
    ("Trend Research", "yt-mod-trend", "04"),
    ("Script Generation", "yt-mod-script", "05"),
    ("Asset Collection", "yt-mod-assets", "06"),
    ("Voice Generation", "yt-mod-voice", "07"),
    ("Subtitles", "yt-mod-subtitles", "07b"),
    ("Video Assembly", "yt-mod-assemble", "08"),
    ("Captions SEO", "yt-mod-captions", "09"),
    ("YouTube Upload", "yt-mod-upload", "10"),
]


def wf_orchestrator():
    trigger = node("When Executed by Another Workflow", "n8n-nodes-base.executeWorkflowTrigger",
                   1.1, {"inputSource": "passthrough"}, [0, 0])
    prepare = node("Prepare Run", "n8n-nodes-base.code", 2,
                   {"mode": "runOnceForAllItems", "language": "javaScript",
                    "jsCode": ORCH_PREPARE_CODE}, [200, 0])
    write_req = node("Write request.json", "n8n-nodes-base.executeCommand", 1,
                     {"executeOnce": True,
                      "command": ("mkdir -p {{ $json.run_dir }} && "
                                  "echo '{{ $json.request_b64 }}' | base64 -d > "
                                  "{{ $json.run_dir }}/request.json && echo WRITTEN")},
                     [400, 0], retry=3)
    check_dup = node("Duplicate Topic Check", "n8n-nodes-base.executeCommand", 1,
                     {"executeOnce": True,
                      "command": ("python3 /data/worker/dedupe.py check-topic "
                                  "--topic '{{ $json.topic }}'")},
                     [600, 0], retry=3)
    if_dup = node("Is Duplicate?", "n8n-nodes-base.if", 2,
                  {"conditions": {
                      "options": {"caseSensitive": True, "typeValidation": "loose",
                                  "version": 2},
                      "conditions": [{
                          "id": "dup-check",
                          "leftValue": "={{ $json.exitCode }}",
                          "rightValue": "1",
                          "operator": {"type": "number", "operation": "equals"},
                      }],
                  }},
                  [800, 0])
    dup_email = node("Notify Duplicate Skipped", "n8n-nodes-base.gmail", 2.2,
                     {"resource": "message", "operation": "send",
                      "sendTo": "={{ $env.EMAIL_TO }}",
                      "subject": "⏭ Duplicate topic skipped",
                      "emailType": "text",
                      "message": ("Hi,\n\nThe topic '{{ $json.topic }}' was already "
                                  "published recently, so this run was skipped to "
                                  "keep the channel original.\n\nRun: "
                                  "{{ $json.run_id }}"),
                      "options": {"appendAttribution": False}},
                     [1000, -120], creds=GMAIL_CRED, retry=3)
    dup_stop = node("Stop (duplicate)", "n8n-nodes-base.noOp", 1, {}, [1200, -120])
    record = node("Record Run (started)", "n8n-nodes-base.executeCommand", 1,
                  {"executeOnce": True,
                   "command": ("python3 /data/worker/dedupe.py record-run "
                               "--request-id '{{ $json.run_id }}' "
                               "--topic '{{ $json.topic }}' --status started")},
                  [1000, 120], retry=3)

    nodes = [trigger, prepare, write_req, check_dup, if_dup, dup_email, dup_stop, record]
    conns = merge_conns(
        chain([("When Executed by Another Workflow", "Prepare Run"),
               ("Prepare Run", "Write request.json"),
               ("Write request.json", "Duplicate Topic Check"),
               ("Duplicate Topic Check", "Is Duplicate?")]),
        {
            "Is Duplicate?": {
                "main": [
                    [{"node": "Notify Duplicate Skipped", "type": "main", "index": 0}],
                    [{"node": "Record Run (started)", "type": "main", "index": 0}],
                ]
            },
            "Notify Duplicate Skipped": {"main": [[{"node": "Stop (duplicate)",
                                                    "type": "main", "index": 0}]]},
        },
    )

    # module chain: Record Run -> M1 -> M2 -> ... -> M8
    prev = "Record Run (started)"
    x = 1200
    for label, mid, _num in MODULES:
        nm = node(f"Module {label}", "n8n-nodes-base.executeWorkflow", 1,
                  {"source": "database", "workflowId": mid, "mode": "once",
                   "options": {"waitForSubWorkflow": True}},
                  [x, 260])
        x += 200
        nodes.append(nm)
        conns = merge_conns(conns, chain([(prev, f"Module {label}")]))
        prev = f"Module {label}"

    # read captions.json (for upload + report)
    read_caps = node("Read captions.json", "n8n-nodes-base.executeCommand", 1,
                     {"executeOnce": True,
                      "command": ("python3 -c \"import json,base64,sys; "
                                  "print(base64.b64encode(json.dumps("
                                  "json.load(open(sys.argv[1]))).encode()).decode())\" "
                                  "{{ $json.run_dir }}/captions.json")},
                     [x, 260], retry=3)
    decode_caps = node("Decode Captions", "n8n-nodes-base.code", 2,
                       {"mode": "runOnceForAllItems", "language": "javaScript",
                        "jsCode": DECODE_CAPTIONS_CODE}, [x + 200, 260])
    # re-call upload with captions attached (it reads json.captions fields)
    upload_call = node("Module YouTube Upload (with captions)",
                       "n8n-nodes-base.executeWorkflow", 1,
                       {"source": "database", "workflowId": "yt-mod-upload",
                        "mode": "once", "options": {"waitForSubWorkflow": True}},
                       [x + 400, 260])
    x += 600

    read_upload = node("Read upload.json", "n8n-nodes-base.executeCommand", 1,
                       {"executeOnce": True,
                        "command": ("python3 -c \"import json,base64,sys; "
                                    "print(base64.b64encode(json.dumps("
                                    "json.load(open(sys.argv[1]))).encode()).decode())\" "
                                    "{{ $json.run_dir }}/upload.json")},
                       [x, 260], retry=3)
    decode_upload = node("Decode Upload", "n8n-nodes-base.code", 2,
                         {"mode": "runOnceForAllItems", "language": "javaScript",
                          "jsCode": READ_FILE_B64_CODE}, [x + 200, 260])
    x += 400

    # report module
    run_report = node("Build Completion Report", "n8n-nodes-base.executeCommand", 1,
                      {"executeOnce": True,
                       "command": "python3 /data/worker/report.py --dir {{ $json.run_dir }}"},
                      [x, 260], retry=3)
    read_report = node("Read report.json", "n8n-nodes-base.executeCommand", 1,
                       {"executeOnce": True,
                        "command": ("python3 -c \"import json,base64,sys; "
                                    "print(base64.b64encode(json.dumps("
                                    "json.load(open(sys.argv[1]))).encode()).decode())\" "
                                    "{{ $json.run_dir }}/report.json")},
                       [x + 200, 260], retry=3)
    decode_report = node("Decode Report", "n8n-nodes-base.code", 2,
                         {"mode": "runOnceForAllItems", "language": "javaScript",
                          "jsCode": READ_FILE_B64_CODE}, [x + 400, 260])
    compose = node("Compose Completion Email", "n8n-nodes-base.code", 2,
                   {"mode": "runOnceForAllItems", "language": "javaScript",
                    "jsCode": COMPOSE_EMAIL_CODE}, [x + 600, 260])
    send_mail = node("Send Completion Email", "n8n-nodes-base.gmail", 2.2,
                     {"resource": "message", "operation": "send",
                      "sendTo": "={{ $json.email_to }}",
                      "subject": "={{ $json.email_subject }}",
                      "emailType": "text", "message": "={{ $json.email_body }}",
                      "options": {"appendAttribution": False}},
                     [x + 800, 260], creds=GMAIL_CRED, retry=3)
    mark_done = node("Record Run (uploaded)", "n8n-nodes-base.executeCommand", 1,
                     {"executeOnce": True,
                      "command": ("python3 /data/worker/dedupe.py update-run "
                                  "--request-id '{{ $json.run_id }}' "
                                  "--field video_url "
                                  "--value '{{ $json.decoded.video_url }}' && "
                                  "python3 /data/worker/dedupe.py update-run "
                                  "--request-id '{{ $json.run_id }}' "
                                  "--field status --value uploaded")},
                     [x + 1000, 260], retry=3)

    extra = [read_caps, decode_caps, upload_call, read_upload, decode_upload,
             run_report, read_report, decode_report, compose, send_mail, mark_done]
    nodes += extra
    chain_pairs = [
        (prev, "Read captions.json"),
        ("Read captions.json", "Decode Captions"),
        ("Decode Captions", "Module YouTube Upload (with captions)"),
        ("Module YouTube Upload (with captions)", "Read upload.json"),
        ("Read upload.json", "Decode Upload"),
        ("Decode Upload", "Build Completion Report"),
        ("Build Completion Report", "Read report.json"),
        ("Read report.json", "Decode Report"),
        ("Decode Report", "Compose Completion Email"),
        ("Compose Completion Email", "Send Completion Email"),
        ("Send Completion Email", "Record Run (uploaded)"),
    ]
    conns = merge_conns(conns, chain(chain_pairs))
    return workflow("YT — 03 Orchestrator", "yt-orchestrator", nodes, conns)


# ─────────────────────────── Module sub-workflows ───────────────────────────

def wf_module(title, wid, script, retry=3):
    trig = node("When Executed by Another Workflow", "n8n-nodes-base.executeWorkflowTrigger",
                1.1, {"inputSource": "passthrough"}, [0, 0])
    run = node(f"Run {script}", "n8n-nodes-base.executeCommand", 1,
               {"executeOnce": True,
                "command": f"python3 /data/worker/{script} --dir {{{{ $json.run_dir }}}}"},
               [200, 0], retry=retry)
    attach = node("Attach Run Context", "n8n-nodes-base.code", 2,
                  {"mode": "runOnceForAllItems", "language": "javaScript",
                   "jsCode": ATTACH_CONTEXT_CODE}, [400, 0])
    return workflow(title, wid, [trig, run, attach],
                    chain([("When Executed by Another Workflow", f"Run {script}"),
                           (f"Run {script}", "Attach Run Context")]))


UPLOAD_BUILD_CODE = r"""
// Build upload.json content from the YouTube node output
const yt = $input.first().json;
const vid = yt.id || '';
const title = $('When Executed by Another Workflow').first().json.title || '';
return [{
  json: {
    ...$input.first().json,
    upload_b64: Buffer.from(JSON.stringify({
      ok: vid ? true : false,
      video_id: vid,
      url: vid ? 'https://youtu.be/' + vid : '',
      title: title,
      privacy: $env.YOUTUBE_UPLOAD_PRIVACY || 'unlisted',
      uploaded_at: new Date().toISOString(),
    })).toString('base64'),
  },
}];
"""


def wf_upload_module():
    trig = node("When Executed by Another Workflow", "n8n-nodes-base.executeWorkflowTrigger",
                1.1, {"inputSource": "passthrough"}, [0, 0])
    check = node("Validate Video File", "n8n-nodes-base.executeCommand", 1,
                 {"executeOnce": True,
                  "command": ("test -s {{ $json.run_dir }}/video.mp4 && "
                              "ffprobe -v error -show_entries format=duration "
                              "-of csv=p=0 {{ $json.run_dir }}/video.mp4")},
                 [200, 0], retry=3)
    read_video = node("Load Video Binary", "n8n-nodes-base.readBinaryFile", 1,
                      {"filePath": "={{ $json.run_dir }}/video.mp4",
                       "dataPropertyName": "data"},
                      [400, 0], retry=3)
    upload = node("Upload to YouTube", "n8n-nodes-base.youTube", 1,
                  {"resource": "video", "operation": "upload",
                   "title": "={{ $json.title }}",
                   "regionCode": "US", "categoryId": "24",
                   "binaryProperty": "data",
                   "options": {
                       "description": "={{ $json.description }}",
                       "tags": "={{ $json.tags_csv }}",
                       "privacyStatus": "={{ $json.privacy_status }}",
                       "notifySubscribers": False,
                       "selfDeclaredMadeForKids": False,
                       "publicStatsViewable": True,
                       "embeddable": True,
                       "license": "youtube",
                   }},
                  [600, 0], creds=YT_CRED, retry=3)
    build = node("Build upload.json Payload", "n8n-nodes-base.code", 2,
                 {"mode": "runOnceForAllItems", "language": "javaScript",
                  "jsCode": UPLOAD_BUILD_CODE}, [800, 0])
    write = node("Write upload.json", "n8n-nodes-base.executeCommand", 1,
                 {"executeOnce": True,
                  "command": ("echo '{{ $json.upload_b64 }}' | base64 -d > "
                              "{{ $json.run_dir }}/upload.json && echo WRITTEN")},
                 [1000, 0], retry=3)
    attach = node("Attach Run Context", "n8n-nodes-base.code", 2,
                  {"mode": "runOnceForAllItems", "language": "javaScript",
                   "jsCode": ATTACH_CONTEXT_CODE}, [1200, 0])
    nodes = [trig, check, read_video, upload, build, write, attach]
    conns = chain([
        ("When Executed by Another Workflow", "Validate Video File"),
        ("Validate Video File", "Load Video Binary"),
        ("Load Video Binary", "Upload to YouTube"),
        ("Upload to YouTube", "Build upload.json Payload"),
        ("Build upload.json Payload", "Write upload.json"),
        ("Write upload.json", "Attach Run Context"),
    ])
    return workflow("YT — 10 Module Upload", "yt-mod-upload", nodes, conns)


# ─────────────────────────── 99 Error Handler ───────────────────────────

def wf_error_handler():
    trig = node("Error Trigger", "n8n-nodes-base.errorTrigger", 1, {}, [0, 0])
    mail = node("Email Execution Error", "n8n-nodes-base.gmail", 2.2,
                {"resource": "message", "operation": "send",
                 "sendTo": "={{ $env.EMAIL_TO }}",
                 "subject": "❌ YT Automation failed: {{ $json.workflow.name }}",
                 "emailType": "text",
                 "message": ("An execution failed.\n\nWorkflow: "
                             "{{ $json.workflow.name }}\nExecution: "
                             "{{ $json.execution.id }}\nNode: "
                             "{{ $json.error.node.name }}\nError: "
                             "{{ $json.error.message }}\n\nRun dir: "
                             "{{ $json.error.context.run_dir || 'n/a' }}"),
                 "options": {"appendAttribution": False}},
                [200, 0], creds=GMAIL_CRED, retry=3)
    return workflow("YT — 99 Error Handler", "yt-error-handler", [trig, mail],
                    chain([("Error Trigger", "Email Execution Error")]))


def main() -> int:
    wfs = [
        wf_scheduler(),
        wf_intake(),
        wf_orchestrator(),
        wf_module("YT — 04 Module Trend Research", "yt-mod-trend", "trend_research.py"),
        wf_module("YT — 05 Module Script", "yt-mod-script", "script_gen.py"),
        wf_module("YT — 06 Module Assets", "yt-mod-assets", "asset_fetch.py"),
        wf_module("YT — 07 Module Voice", "yt-mod-voice", "tts.py"),
        wf_module("YT — 07b Module Subtitles", "yt-mod-subtitles", "subtitles.py"),
        wf_module("YT — 08 Module Assemble", "yt-mod-assemble", "assemble.py"),
        wf_module("YT — 09 Module Captions", "yt-mod-captions", "captions_seo.py"),
        wf_upload_module(),
        wf_error_handler(),
    ]
    # deterministic node ids
    counter = [0]
    for w in wfs:
        for n in w["nodes"]:
            n["id"] = f"{w['id']}-{counter[0]}"
            counter[0] += 1

    for w in wfs:
        path = OUT / f"{w['id']}.json"
        path.write_text(json.dumps(w, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"wrote {path.name} ({len(w['nodes'])} nodes)")

    # quick structural validation
    known = {"n8n-nodes-base.scheduleTrigger", "n8n-nodes-base.gmail",
             "n8n-nodes-base.gmailTrigger", "n8n-nodes-base.code",
             "n8n-nodes-base.executeCommand", "n8n-nodes-base.if",
             "n8n-nodes-base.noOp", "n8n-nodes-base.executeWorkflow",
             "n8n-nodes-base.executeWorkflowTrigger", "n8n-nodes-base.readBinaryFile",
             "n8n-nodes-base.youTube", "n8n-nodes-base.errorTrigger"}
    errors = 0
    for w in wfs:
        names = {n["name"] for n in w["nodes"]}
        for n in w["nodes"]:
            if n["type"] not in known:
                print(f"  !! unknown node type {n['type']} in {w['id']}")
                errors += 1
        for src, outs in w["connections"].items():
            if src not in names:
                print(f"  !! connection source '{src}' missing in {w['id']}")
                errors += 1
            for branch in outs.get("main", []):
                for e in branch:
                    if e["node"] not in names:
                        print(f"  !! connection target '{e['node']}' missing in {w['id']}")
                        errors += 1
    print("validation:", "OK" if errors == 0 else f"{errors} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
