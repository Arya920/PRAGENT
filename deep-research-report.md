# Architecture Overview  
Build the PR-reviewer as a single “agent” (not a one-shot chatbot) that **loops** over planning, action, and observation.  It should treat the **PR request and RULES.yaml** as its environment. On each turn it decides which check to run (with a deterministic tool), executes it, observes the result, and then decides the next action. This loop continues until all relevant rules have been checked and a conclusion is reached. The system enforces strict **permissions and stop conditions** to avoid endless loops or unsafe actions. Human oversight is built in: the agent never auto-posts findings without final approval and re-checks, reflecting the principle that “automation doesn’t mean removing humans”.  

## Key Components  
- **Planner/LLM:** The language model (acting as the agent) that reasons about the goal (“Review PR X against RULES.yaml”) and decides which actions/tools to invoke. It maintains a conversation-like context that includes the PR data, found rules, partial findings, and the plan.  
- **Tool Registry & Executor:** A catalog of deterministic tools the agent can call. Each tool has a name, description, and a strict input schema. Tools might include: “get_pr_metadata”, “read_rules_yaml”, “list_changed_files”, “search_code_for_pattern”, “run_static_analyzer”, and “publish_review_comment”. The executor safely runs these tools (no unrestricted shell commands!) and returns structured results.  
- **Observer/State Manager:** Captures all tool outputs and intermediate observations. It keeps an explicit **agent state** object (e.g. current step, known files, rules list, findings, errors, approvals needed) as the single source of truth. Every iteration’s results are appended here.  
- **Validator/Verifier:** After each action (especially after writing any report), a verification step checks consistency. This can be an automated “grader” that ensures each flagged issue has code evidence, all tools executed successfully, and no rule is falsely triggered.  
- **Approval Workflow:** Before finalizing or posting any review comments, the agent summarizes its findings and awaits a human’s confirmation. High-severity or uncertain issues are explicitly marked for human review, honoring the “no answer without human review” guideline.  

## Tool Categories (Deterministic Executors)  
Design tools in three categories:  
- **Data/Context Tools:** Fetch information about the PR and codebase. E.g., `get_pr_metadata(pr_id)` retrieves title/description; `list_changed_files(pr_id)` lists files and diff stats; `read_file(path)` or `get_file_diff(path)` gets code content. Also `read_rules_yaml(path)` to load the repository’s RULES.yaml. These return structured data (lists, text, etc.) without side effects.  
- **Analysis Tools:** Examine code or rules. Examples: `search_code(pattern, paths)` finds instances of a pattern; `static_analyze(lang, path)` runs a linter or static checker (with results in JSON); `parse_rules(rules_text)` converts RULES.yaml into a structured rule set (IDs, conditions, messages). These tools help detect if a change violates a rule.  
- **Action/Reporting Tools:** These have side effects (posting comments, creating issues, etc.). For safety, keep these minimal. E.g., `format_finding(rule_id, evidence, location)` could generate a draft summary; `publish_review_comment(comment)` would post to GitHub (only used after human approval).  

All tools should follow a strict schema. The agent must call tools by name with JSON-like arguments, and the system must return results as a structured message.  This ensures clear communication (no hallucinated tool names or free-form commands).  

## State & Findings Schema  
The agent’s **state** should track:  
- **PR Context:** PR ID, title, author, target branch, changed files list, diff snippets.  
- **Rules Set:** Parsed contents of `RULES.yaml` (e.g. a list of `{id, description, severity, condition, message}`).  
- **Plan/History:** A log of “decisions” made, tools called, and observations. Also a pending task list.  
- **Findings:** Each potential violation or note is recorded as a structured finding, e.g.:  
  ```
  {
    rule_id: "RULE-123",
    description: "Uses deprecated API",
    severity: "HIGH",
    file: "src/utils.py",
    lines: [42,43],
    evidence: "\"old_api_call\" appears in diff",
    status: "PENDING_REVIEW"  // or CONFIRMED
  }
  ```  
  This schema ensures **traceability**: every finding explicitly links to the rule and the code evidence (lines or diff snippet). The agent should update a finding’s status (e.g. mark as resolved or false positive) as it validates.  
- **Approval Flags:** Indicators if any finding is “under review” or requires human approval.  

Storing state (e.g. in-memory or a simple database) prevents “forgetting” earlier steps. At each reasoning turn, the agent receives the full state as context so it never re-checks the same thing twice or loses track of earlier evidence.  

## Execution Loop (Agent Decision Flow)  
1. **Initialization:** The agent is given the goal (“Review PR X against rules”). It immediately calls tools to load the PR data and rules: e.g. `get_pr_metadata`, `list_changed_files`, `read_rules_yaml`. The initial state is populated with PR info and all rules.  
2. **Identify Relevant Rules:** Based on changed file types or keywords, the agent narrows down which rules *might* apply. (For example, if RULES.yaml contains a “No database access in API layer” rule and the PR touches `api/`, this rule becomes relevant.) It plans a sequence: e.g. “Check RULE-DB1 against files in `api/`, then check RULE-SEC1 on all code.”  
3. **Iterative Checking:** The agent enters a loop:  
   - **Planner:** The LLM reviews current state and remaining tasks. It decides *which rule to check next* and with which tool. For example: “To check RULE-XYZ (forbid direct SQL queries), I will search changed code for regex `exec\\(`.”  
   - **Tool Call:** The chosen tool runs (e.g. `search_code(regex="exec(", paths=["changed_files/..."])`).  
   - **Observation:** The tool returns results (list of matches). This is added to state.  
   - **Analysis:** Based on the result, the agent (LLM) reasons: If matches found, it creates a Finding entry with evidence; if none found, it marks that rule as satisfied for this PR.  
   - **Replan:** The agent updates its plan. If a tool found something unexpected (like a new related file), it may insert new checks into the plan.  
   - **Repeat:** Back to Planner for the next action. This loop continues until all planned checks are done or a stopping condition (too many issues, etc.) is triggered.  

   Throughout, the loop follows the standard agent pattern: **Reason → Act (tool) → Observe → Update**.  

4. **Validation Loop:** After initial pass, the agent runs a validation step. It might invoke linting or static analysis tools on the changed files to double-check no rule was missed. A deterministic “grader” checks that every flagged finding has supporting code evidence and that no false alarms were raised. If inconsistencies appear, the agent revises or discards findings.  

5. **Human Approval:** Before finalizing the review, the agent compiles a concise report of findings. Any `HIGH`-severity or ambiguous issues are flagged with status `PENDING_REVIEW`. The agent stops the loop and waits for a human to review these flagged items. No comments are published without this gate.  

6. **Completion:** Once the human reviewer confirms or dismisses issues, the agent can use a posting tool to submit the review (or just return the structured report if fully automated). A summary of all checked rules (violated or passed) is included. The final state is logged for audit.  

## Rule Processing & Traceability  
- **Interpreting RULES.yaml:** The agent should parse RULES.yaml into structured rules (possibly via a `parse_rules` tool). Each rule might have a condition type (e.g. “no calls to deprecated functions”, “enforce pattern”). The agent’s logic should map rule conditions to analysis strategies (regex search, AST check, config lookup, etc.).  
- **Rule-to-Evidence Mapping:** For any rule violation, the agent must produce concrete evidence. E.g. “RULE-001: Using `system()` is banned → Found in `utils.py:27-28: system('rm -rf')`. Details: rule says do not use `system()`, and indeed the diff shows it.” This ensures every claim is backed by actual code context.  
- **Findings Schema:** As described above, each finding is a structured record linking rule to code snippet. This avoids free-form claims. It also allows post-review analysis or metrics on which rules are most broken.  

## Validation Gates & Failure Handling  
- **Independent Checks:** Incorporate built-in verification. For instance, run a static code analyzer or linter as a sanity check. If the agent missed something or flagged a benign change, the verifier catches it. This is akin to the “verification loop” in LLM agents.  
- **Failure Modes:** If a tool call fails (e.g. cannot fetch PR data) or returns an error, the agent should catch it and either retry or mark the task as failed in state. It should never produce an answer that assumes success without evidence.  
- **Stopping Conditions:** The loop stops when all rules are addressed or a predefined iteration limit is reached (to avoid infinite loops). If critical errors occur, the agent aborts and signals for human intervention.  

## Security & Boundaries  
- **Read-Only Mode:** All tools should operate read-only on the code (except final comment posting after approval). The agent never modifies the repository.  
- **No Arbitrary Code:** Do not allow the LLM to run unvetted shell commands. All actions go through the controlled tool APIs.  
- **Permission Control:** Ensure the agent only has access to PRs and repos it’s supposed to. Credentials for GitHub or scanners should be managed securely and not exposed in prompts.  

## Master Prompt / Agent Instructions (Concept)  
- **Role & Behavior:** In system instructions, define the agent as a **“Specialized Autonomous PR Review Agent”**. Emphasize its expertise in code, security, and architecture. Instruct it to plan step-by-step, to explain its reasoning only within the internal plan (not in final user output), and to act with caution.  
- **Tools Description:** List each available tool with name, purpose, and input schema. For example:  
  - *get_pr_metadata(pr_id):* fetch title, description, author, labels.  
  - *list_changed_files(pr_id):* return changed file paths and line counts.  
  - *read_file(path):* return file contents.  
  - *search_code(pattern, path):* return matches.  
  - *static_analyze(rule_id, paths):* run a tailored check.  
  - *format_finding(...), publish_review(...)*, etc.  
  This lets the agent know exactly how to call them.  
- **Goals & Constraints:** The prompt should state clearly: “Your goal is to check all rules defined in RULES.yaml against the given PR. For each rule, determine if the PR breaks it, and gather evidence. Do not infer anything beyond the code diff and rules. Do not post any comments until final human approval is given. If uncertain, escalate rather than guess.”  
- **Output Format:** Specify a structured output (or “Answer Schema”) so the LLM outputs a JSON or bullet list of findings. For instance:  
  ```
  Findings: [
    {rule: "RULE-001", severity: "HIGH", status: "VIOLATED", file: "x.py", lines: [10-15], evidence: "..."}, 
    …
  ]
  ```  
  This clarity prevents free-text hallucinations.  
- **Reasoning Steps (Hidden):** Encourage the agent to internally enumerate steps (like a planning chain-of-thought), but only reveal the final verified summary. This mirrors the ReAct pattern.  

A concise **master specification** might read (example bulletized summary):  
- *System Prompt:* “You are an expert autonomous code-reviewer agent. When given a PR URL and a RULES.yaml file, you must **iteratively** analyze the PR against each rule. You have tools {list tools with schemas}. Use the agent loop: Plan which rule to check, call the appropriate tool(s), record evidence, and repeat. Maintain an internal state of findings. Each finding must cite specific code lines (evidence) when marking a rule violated. If any doubt or high risk, set status to “needs human review”. Never output final review comments until told to finalize. Your final answer should list all rule checks with results (PASS/FAIL), including evidence for failures.”  

This approach provides a blueprint for any LLM-based agent framework. It clearly separates **deterministic tool execution** (code reading, search, static checks) from **LLM reasoning** (planning, interpreting results, writing summary). It also embeds verification and human oversight as required gates. With this design, the agent can autonomously review a PR for rule violations in a reliable, auditable way, yet always “play safe” by seeking approval on critical outputs.

**Sources:** Agentic architectures and best practices, emphasizing structured tool use and verification.