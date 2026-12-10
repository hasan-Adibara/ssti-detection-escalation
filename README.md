# SSTI: detection ladders, engine fingerprints, and the walk to code execution

Server-side template injection hides in the features teams forget are templates: email bodies with variable substitution, PDF and invoice generators, CMS preview panes, theme editors, marketing-content fields, error pages composed from user input. Detection is easy once you probe correctly; the real work is the engine fingerprint and the escalation chain, which differ enough per engine that a generic payload list is worse than useless -- it trips filters, burns requests, and teaches you nothing. My operating thesis after years of chasing these: SSTI is not a filter problem, it is a design decision -- user input and program code passing through the same compiler -- and no payload hygiene fixes a design decision.

I map the whole class with what I call the evaluation spectrum. Every injection point sits somewhere on a line from "text substitution" (the value is escaped and inserted, nothing evaluates) through "expression evaluation" (arithmetic and property access run, arbitrary calls blocked) to "code execution" (the template language is the application language). The spectrum matters because each stage has its own evidence, its own severity, and -- the part operators miss -- its own walk length: from expression evaluation to execution it is one hop in Freemarker and ERB, three to six hops in sandboxed Jinja2, and sometimes unreachable in locked-down Twig. Estimating walk length up front tells you whether the sink is worth the afternoon: a Freemarker sink at one hop is a finding before lunch; a sandboxed Jinja2 sink with published bypasses already patched is a research project, not an engagement task.

## The detection ladder, in order

Step one is confirming evaluation, not engine identity. Submit syntactically inert arithmetic markers for the engine families and look for the 49:

```
{{7*7}}   ${7*7}   #{7*7}   <%= 7*7 %>   #set($x=7*7)$x
# a deliberate syntax error in each family then names the engine:
# jinja2.exceptions.TemplateSyntaxError / freemarker.core / erb.rb
```

Differing results between families narrow the engine before you fire anything aggressive. Step two is fingerprinting through the error surface: a deliberate syntax error in Jinja2 produces a `jinja2.exceptions.TemplateSyntaxError` traceback that often names the template path and line; Twig names itself and its Symfony integration; Freemarker errors surface `freemarker.core` in the stack with the template name; ERB surfaces `SyntaxError` from `erb.rb`. The errors also map the injection context -- raw text block, attribute value, or inside a code position -- which changes the breakout syntax completely. What I watch teams get wrong: they fire the full RCE payload from a cheat sheet as the first request, the WAF or a sandbox eats it, and they conclude there is no SSTI when detection never actually happened. Two inert requests before any live payload, every time.

## The operator decision path

The first fork arrives at the first 49. The arithmetic rendered -- evaluation confirmed. The tempting option is to walk straight to the class-walker or the Execute utility, because execution is the finding and you can see the path. Wrong turn, and the reason is blast radius: on production, the escalation payload may throw inside a shared template-rendering pipeline, taking down the email queue or the PDF service for real users while you debug. The right move is a two-request staging step: first confirm the injection context's persistence (does the value render once and vanish, or is it cached/stored?), then build the escalation in the least destructive syntax available -- class enumeration (a read-only introspection) before object instantiation, `id` before anything with side effects. If the render is cached or stored, the escalation payloads fire on every subsequent viewer, and your staging just told you that before it happened.

The second fork: the sandbox blocks your walker. `{{ ''.__class__ }}` returns an access error, and the tempting option is to abandon the target -- "sandboxed, safe, move on." Wrong turn, for two reasons. First, sandbox policy is a denylist in most configurations, and the error message itself names what was denied, which maps the policy for free. Second, the sandbox governs one feature's rendering call; the same application frequently renders the same user input elsewhere (preview, export, alternate email field) through an unsandboxed call -- the media-sector pattern below. The right move is enumerating the rendering call sites before judging the sandbox, and only then deciding whether a documented bypass history applies.

The third fork is the blind injection point that never echoes. A stored template field renders only in a nightly batch email. The tempting option is to mark it inert -- no echo, no demo, no finding. Wrong turn when the rendering happens on a schedule you can observe: a time-based payload (a CPU-burn loop sized to add a detectable 2-3 seconds to the batch window) or an OOB callback through any template function with I/O reach converts the inert field into a confirmed evaluation with one rendered batch. The right move is asking when and where the template renders before scoring it -- the question is never "does it echo to me," it is "does it render at all."

## Escalation per engine family

Python and Jinja2: the canonical path is the class-walker -- `{{ ''.__class__.__mro__[1].__subclasses__() }}` enumerates loaded classes, and from there you reach one that touches `subprocess` or `os`. Jinja2's SandboxedEnvironment blocks attribute traversal into unsafe names, but it has a long bypass history and unsandboxed apps (the majority) leave `config`, `lipsum`, and `cycler` globals exposed. Twig on Symfony historically offered the `_self` environment object in older versions; modern Twig escalates through the `filter`/`map` callbacks reaching PHP functions where the security policy permits. Freemarker on Java is the most direct engine in the field: its `Execute` utility (`<#assign ex="freemarker.template.utility.Execute"?new()>${ex("id")}`) and the `?new` builtin over arbitrary classes mean template authorship is code execution unless the classloader is restricted -- the `NewBuiltinClassResolver` setting (UNRESTRICTED_RESOLVER versus SAFER_RESOLVER) decides it, and it is frequently left at default. Thymeleaf is subtler: it only preprocesses expressions in `__${...}__` form, and user input landing in a fragment expression (`th:fragment`/`~{...}`) is the usual reachable sink. ERB on Ruby is `<%= system(...) %>` if the binding allows, which it usually does because ERB was never designed as a sandbox. Java stacks deserve patience: the classpath is enormous, and an arbitrary-object path often needs two or three hops through utility classes before the process spawn.

```
# Jinja2: enumerate classes reachable from an empty string's MRO
{{ ''.__class__.__mro__[1].__subclasses__() }}
# Freemarker: direct Execute utility instantiation
<#assign ex="freemarker.template.utility.Execute"?new()>${ex("id")}
# ERB: binding permitting, this is simply Ruby
<%= `id` %>
```

The walk-length arithmetic is what keeps Java escalation sane. A modern Spring classpath carries 15,000 to 30,000 classes; the class-walker equivalent in a Freemarker/OGNL context enumerates them, and the useful ones (runtime exec helpers, script engine factories, expression evaluators) number in the dozens. That ratio -- dozens of doors in a building of tens of thousands -- is why enumeration dumps are the working artifact: you are not searching, you are filtering a list you already hold.

## The blind and cached variants

Not every SSTI echoes. When output is written to a file, sent by email, or stored for later rendering, the classic blind channels apply: time-based probes (an expression that sleeps or loops -- `{{ range(1,900000000)|sum }}`-style CPU burn in Jinja2, `Thread.sleep` reachability on Java), OOB callbacks through any template function that performs I/O or HTTP, and differential rendering across two requests that hit the same stored template. The stored case changes the risk model completely: you are not injecting into your own response, you are poisoning a template other users or the platform will render, which turns a self-inflected bug into a persistent compromise of other sessions. Test where the template is persisted and who renders it before dismissing a non-echoing injection point as inert. The cached variant is nastier: some CMS platforms cache the *rendered* template, so a probe injected once fires for every subsequent viewer, and your arithmetic marker shows up in someone else's page -- which is evidence you must handle carefully, because persistent template state can break a production page and that is your problem, not the client's.

## Opsec and cost accounting

SSTI testing's noise ledger is dominated by two entries. The first is the arithmetic probe burst: five markers across ten fields is fifty requests, all logged, all matching the WAF's SSTI ruleset (OWASP CRS 932xxx class) if a WAF sits in front -- keep round one to one field at a time and the pattern stays lost in normal admin traffic. The second, and the one that ends engagements badly, is the failed escalation on a stored or cached template: your broken payload renders for every viewer until someone purges the cache, and on a production CMS that is a visible defect with your syntax in it. The cost accounting by technique: inert arithmetic markers cost almost nothing; error-based fingerprinting costs one visible stack trace (which may itself be a finding -- verbose errors leak template paths); class enumeration is read-only but produces large unusual responses; actual command execution is the loudest step in the entire chain by a wide margin, because a process spawn from a web worker shows up in host telemetry (Sysmon Event ID 1 on Windows, auditd execve on Linux) that even modest estates collect. My rule on production engagements: command execution is demonstrated once, with `id`, on the client's timing approval, and everything else stays at the introspection tier. The evidence survives triage either way -- engine named, context mapped, evaluation proven -- and the client's on-call does not spend the evening explaining a stray process to their SOC.

## Failure modes and how they lie to you

The first failure is the marker that never arrives because the field is sanitized before templating. You send `{{7*7}}`, the response shows `{{7*7}}` unchanged, and the conclusion writes itself: not a template sink. Wrong recovery for a subtle reason -- HTML-escaping and template-evaluation are different layers, and an escaped echo proves nothing about a field consumed after unescaping, or by a second rendering pass (email preview of the saved value, PDF export of the stored text). How you notice: the value round-trips through storage anywhere. Right recovery is re-probing from the consumer side -- edit the stored value to the marker, then trigger every downstream consumer of that field, because the injection point is wherever rendering happens, not wherever the form is.

The second failure is the sandbox that half-blocks. Your walker throws a permission error mid-chain, you conclude the sandbox holds -- but the error fired at `__subclasses__` while `__mro__` traversed freely, and the policy is a denylist with a gap one hop away. How you notice: the error message names the blocked attribute, and different attributes error differently. Wrong recovery is treating one block as a wall. Right recovery is mapping the policy attribute by attribute (each probe is one request and one error message) -- sandboxes fall at their gaps, not at their walls, and the gaps are enumerable.

The third failure is the cached-template self-poison. Your probe string is now stored in the rendered cache and every visitor's page shows `49` or a broken fragment. How you notice: the marker appears on pages you never submitted it to. Wrong recovery is re-submitting corrections into the same field, which re-poisons with every attempt. Right recovery is stopping, identifying the cache key (usually the template identifier plus field version), and asking the client to purge the specific entry -- then, before continuing, establishing whether renders are cached at all, because every further probe inherits the same persistence. I learned this one by breaking a client's pricing page for twenty minutes with an arithmetic marker; the finding was real, the ordering was not.

## The report-grade confirmation standard

What makes an SSTI finding survive triage is the same discipline as any injection class: prove evaluation, then prove impact, and keep the payloads reversible. My confirmation sequence ends with a self-contained proof that names the engine and the context in one response -- for Jinja2, an expression that concatenates the engine's version or the template name into the rendered output. Record the exact marker that first produced arithmetic output, because the remediation team will want the minimal reproducer, not the exploit chain. And distinguish clearly in the write-up between template evaluation confirmed (Low on a low-sensitivity field) and code execution proven (Critical, full stop) -- clients downgrade SSTI reports constantly when the tester never got past `7*7`, and the downgrade is fair if you could not show the walk.

## Sandbox reality and what it means

Defenders consistently make two errors. First, they assume the template engine is safe because it is sandboxed -- Jinja2's SandboxedEnvironment and Twig's sandbox policy are real mitigations, but both have published bypass history, and sandbox configuration drifts with every engine upgrade. Second, they fix the visible feature and leave the sibling features, because the vulnerability is not in one field but in the architectural decision to pass user input through a template engine at all. The durable fixes are structural: never pass raw user input as template source -- pass it as data to a fixed template (`render_template_string` fed a constant, with user input as the context variable, is safe; the reverse is not); restrict the engine to a locked-down environment with `SandboxedEnvironment` plus an attribute allowlist; and treat any feature that lets users author template syntax as equivalent to letting them author code -- because it is. What remains observable when the attack succeeds is the rendering telemetry itself:

| Signal | Telemetry | Meaning | Noise |
|---|---|---|---|
| 7*7-class arithmetic in parameters | WAF/app logs, body inspection | SSTI probing | medium (scanners) |
| Template exception naming engine | app error log, `TemplateSyntaxError` | fingerprinting in progress | low |
| Sandbox attribute-error strings | `SecurityError`/`attr` warnings | sandbox escape attempt | low |
| New outbound connections from app tier | Sysmon Event ID 3, egress logs | OOB confirmation or payload fetch | very low |
| Rendered template changing for other users | CMS audit log, cache diff | stored template poisoning | none |

One write-up changed how I handle these: on a media-sector engagement the SSTI lived in a "sender name" field of an email campaign builder, and the first two testers before me had tested the *body* field and reported the feature clean. The engine evaluates every interpolated field in the template, not the one with the big text box -- so when you find one SSTI, check every feature built on the same rendering call, because one sink is rarely alone.

**Template injection is not a filter problem -- it is the moment a developer decided user input and program code should go through the same compiler, and no payload list fixes a design decision.**

## The Dialectic

Objection one: "Modern frameworks escape everything -- SSTI is a 2015 problem." Escaping handles data; it does nothing for source. The injection happens when user input reaches the template engine as source -- `render_template_string(user_input)` instead of `render_template(fixed, v=user_input)` -- and no autoescape changes that. The features that produce these calls (PDF generators, email builders, preview panes) are assembled after the framework security defaults were written, usually from a Stack Overflow answer. Objection two: "Sandboxes contain the damage." The sandbox governs one rendering call, both major sandboxes have bypass history, and the same input usually reaches an unsandboxed sibling call. Objection three, the honest one: "Nobody would design it this way -- it is one legacy endpoint." Agreed -- SSTI is one endpoint where user input crossed into the compiler, so the fix is finding the call site. But the objection cuts the other way: the pattern that produced one endpoint usually produced siblings, and the sibling check is part of the assessment.

## The End-to-End Trace

One engagement, condensed to its sequence. Minute one: the marketing-content field on a campaign builder returns `49` from `{{7*7}}` -- Jinja2 family. Minute three: a syntax error returns a `TemplateSyntaxError` naming the template path -- engine confirmed, renders server-side. Minute five: the persistence probe -- save the field, reload the preview, the marker renders again: stored. No live escalation until cache behavior is known. Minute twelve: the sibling sweep -- the builder also renders sender name, subject, and footer through the same call; sender name is unsandboxed, the body sits behind `SandboxedEnvironment`. Minute twenty: class enumeration finds a subclass wrapping `subprocess`. Minute twenty-five, on approval: `id` renders in the preview. Report: stored SSTI, unsandboxed render, command execution proven once. Three prior tests had marked the body field clean and stopped -- the sibling sweep was the entire finding.

## The Actor-Tier Analysis

Who actually exploits SSTI, and what they do with it.

| Actor tier | Typical sink they use | Objective | What stops them |
|---|---|---|---|
| opportunistic scanner | public preview/export endpoints | defacement, proof of access | WAF CRS 932xxx rules, field escaping |
| organized intrusion actor | stored template fields, email builders | persistent server foothold | sandbox + structural fix (input as data) |
| insider / low-trust user | CMS theme or template editors | code execution by design | treating template authorship as code authorship |
| ransomware operator | anything reaching exec on internet-facing apps | deployment staging | egress control, host telemetry on process spawn |

The scanner tier produces the "we tested SSTI, we are fine" confidence the organized tier exploits quietly through a stored field. The insider tier is unique to this class -- CMS features that let marketing users edit templates are code-authorship interfaces in a content-management costume, and access belongs with engineering governance, not marketing permissions. Prioritization: structural call-site fix first (kills every tier), sandbox second, WAF rules last -- they stop only the noisiest tier.

## The Detection Rule

The best-yield rule is host telemetry on the render worker. Condition: a process spawn (`execve`/Sysmon Event ID 1) from a web or rendering worker where the command is a shell or interpreter (`sh`, `bash`, `python`, `powershell`) and no deploy or CI process sits in the parent chain. Threshold: any occurrence is critical on a production tier. Pairs with a WAF/app-log rule on arithmetic markers in parameters (`7*7`, `{{`, `${`, `<%=`) at low severity -- the scanner fingerprint -- and an error-log rule on template exceptions naming engine internals (quieter fingerprinting). Known false positives: image pipelines (ImageMagick delegates shell out legitimately), PDF renderers with embedded scripting, and scheduled batch renders (allowlist the service account). Tune the parent-chain check first: legitimate renderers sometimes shell out, but almost never from a request-triggered worker.

## Hunt-Next

Where the class is going and what I test next, in yield order. First: template engines in AI application stacks -- prompt builders interpolating user input through Jinja2-style engines before model calls, SSTI with a model downstream and an exfiltration channel in the template HTTP reach. Second: low-code and internal-tool platforms, where admins author expressions in template syntax with database credentials attached. Third: document-generation SaaS, where customer input reaches template engines in vendor infrastructure the customer cannot patch. Fourth: systematic sibling-call sweeps -- most reports find the first sink and stop. Fifth: new sandbox releases, tested against their published bypass history within weeks of each patch. The engines get safer; the features on top of them keep being assembled by whoever ships the sprint.

---

**Hasan Adibara** -- Pentest Team Lead (MTN Irancell), Red Team Operations, Web & Network Penetration Testing. PTES / OWASP / MITRE ATT&CK.
