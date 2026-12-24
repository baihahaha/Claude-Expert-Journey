"""M09.1 self-test: 30 original questions, one per CCAR-F task statement. Don't read this file before you take the test.

    ITEMS, paper, score, review   -> print the test, score your answers by domain, explain the mistakes
    model_takes_test              -> quality check of the questions with Claude (with and without the question text)
"""
from __future__ import annotations

import json
import random
from typing import Any, Optional

from certkit.audit_f import DOMAINS, TASKS, WEIGHTS

# task: (question, right options, wrong options, explanation). Options are shuffled with a fixed seed.
_RAW = {
"1.1": ("An insurer runs its own agent loop. The loop ends as soon as a response contains text. In 8% of cases the response says \"I'll check the policy next\" and also contains a tool call, and the customer gets no answer. What should change?",
    ["Continue while stop_reason is \"tool_use\" and finish when it is \"end_turn\"."],
    ["Finish when a response contains text, but run the tool calls in it first.", "Finish when a response contains text and no new tool result arrived in the previous turn.", "Continue until the iteration limit is reached, and then return the last text."],
    "Text and tool calls can come in the same response. Only stop_reason says whether the turn is over."),
"1.2": ("A research system has five subagents. Every request goes through all five, even \"What was the revenue of company X last year?\". Answers take 90 seconds and are expensive. What is the best change?",
    ["Let the coordinator analyse the request and call only the subagents it needs."],
    ["Give each of the five subagents a separate subtopic, so that their work does not overlap.", "Start all five subagents in one response, so that they run in parallel.", "Let the coordinator check the report for gaps and call the subagents again where needed."],
    "Choosing subagents by the needs of the request is the coordinator's job. Parallel calls save time, but the unnecessary work and its cost remain. Checking for gaps helps with incomplete reports, which is not the problem here."),
"1.3": ("A synthesis subagent writes reports without sources. Its prompt says: \"Combine the research findings above into a report.\" The coordinator's conversation contains all findings with their URLs. What is the cause and the fix?",
    ["The subagent doesn't see that conversation; put the findings and their sources into its prompt as structured data."],
    ["The subagent receives too much text; pass it only a short summary of the findings.", "The findings contradict each other; let the coordinator reconcile them before the synthesis.", "The subagent has too many tools; restrict it to those it needs for writing."],
    "Subagents start with their own context. Whatever they need must be in the prompt, with the sources as separate fields."),
"1.4": ("A customer writes one message: a wrong delivery address, a double charge and a question about the warranty. The support agent solves the address and closes the case. Which design fits best?",
    ["Split the message into three items, work on them with the same customer data, and give one combined answer."],
    ["Pass the case to a person, with a structured summary of the three concerns.", "Block the closing of a case in code until the customer's identity has been verified.", "Handle the three concerns in a fixed chain in which each step sees only the result of the one before."],
    "Split the request into separate concerns, investigate them (in parallel if possible) with shared context, and combine the results."),
"1.5": ("Three MCP servers return dates as Unix time, as ISO 8601 and as DD.MM.YYYY. The agent sometimes compares them wrongly. You cannot change the servers. What is the most reliable solution?",
    ["A PostToolUse hook that converts all dates to one format before the model sees them."],
    ["A PreToolUse hook that checks the date format in the agent's calls.", "Rules in the system prompt, with an example for each of the three formats.", "A PostToolUse hook that rejects results in the wrong format, so that the agent repeats the call."],
    "PostToolUse can change results before the model processes them. Rejecting them doesn't help, because the server returns the same format again."),
"1.6": ("An agent gets this task in an unknown repository: \"Find out why our nightly jobs have become slower.\" Which way of splitting the work fits?",
    ["Look at the structure and the slowest jobs first, then create the next subtasks from what is found."],
    ["Check each job separately with the same list of steps, then compare the results in a final pass.", "Start one subagent per job with the same brief, and combine their reports at the end.", "Write a complete plan first, have it approved, and then carry it out unchanged."],
    "Open investigations need a plan that adapts. Fixed chains suit predictable work, such as the same checks for every file."),
"1.7": ("Yesterday you analysed 40 files in a named session. Overnight a colleague changed three of them. You want to continue. What is the most efficient reliable way?",
    ["Resume the session, name the three changed files and have them read again."],
    ["Start a new session with a structured summary of yesterday's results.", "Fork yesterday's session and continue in the copy.", "Resume the session and compact the conversation before you continue."],
    "Most of the context is still valid, so resuming is worth it, but the session doesn't know about the changes unless you say so. A new session with a summary is better when most results are out of date."),
"2.1": ("Two tools have clear, distinct descriptions: find_report searches existing reports, and build_report creates new ones. The system prompt says: \"For anything about reports, use build_report.\" Users who ask for an existing report get a new one. What should you do first?",
    ["Remove or correct the sentence in the system prompt."],
    ["Rename build_report to create_new_report, so that its purpose is clear.", "Extend both descriptions with example requests and boundaries.", "Split build_report into smaller tools, each with its own contract."],
    "Keyword-like instructions in the system prompt can override good descriptions. The descriptions are already clear, so improving them doesn't remove the cause."),
"2.2": ("When the order database times out, an MCP tool returns an empty list and no error. The agent then tells customers that they have no orders. What should the tool return for a timeout?",
    ["isError: true with the category \"transient\", isRetryable: true and a short explanation."],
    ["isError: false with an empty list and the text \"no orders found\".", "isError: true with the category \"validation\", isRetryable: false and a short explanation.", "isError: true with the category \"business\", isRetryable: false and a text for the customer."],
    "A failed access is not an empty result. The category and the retry flag tell the agent what makes sense next."),
"2.3": ("A report-writing subagent has access to 16 tools. Sometimes it sends e-mails or starts web searches while summarising. It often has to look up a single exchange rate. Which TWO changes are best?",
    ["Give it only the tools that its role needs.", "Give it one small tool that looks up exchange rates."],
    ["Use tool_choice to force a specific tool in the first step.", "Send each exchange rate question through the coordinator to the research subagent.", "Extend the descriptions of all 16 tools with examples and boundaries."],
    "Fewer, role-specific tools prevent misuse. A small tool for a frequent need saves the detour through the coordinator."),
"2.4": ("Everyone who clones the repository should be able to use the team's ticket system through MCP. The access token must not be in the repository. Which configuration fits?",
    ["An entry in .mcp.json in the project that refers to the token as ${TICKET_TOKEN}."],
    ["An entry in ~/.claude.json on each computer that refers to the token as ${TICKET_TOKEN}.", "An entry in .mcp.json in the project with a read-only token that expires after 30 days.", "An entry in .claude/settings.json in the project that allows the ticket tools for everyone."],
    "Project scope shares the server with the team, and the variable keeps the secret out of version control. ~/.claude.json is personal: it doesn't come with a clone."),
"2.5": ("Claude Code should change the third of four identical blocks in a file. Edit fails because the text is not unique, and there is no unique text around it. What is the reliable next step?",
    ["Load the whole file with Read and write the changed version with Write."],
    ["Repeat Edit with a longer piece of text that includes the lines before the block.", "Find the line number with Grep and repeat Edit with the same text.", "Find all files that contain the block with Glob and edit each of them."],
    "Edit needs a unique match. Without one, Read plus Write is the fallback. Grep and Glob only search."),
"3.1": ("In all older sessions Claude follows the team's naming rules, but not for a new colleague with a fresh clone. The rules are in ~/.claude/CLAUDE.md on the other computers. What is the right fix?",
    ["Move the rules to the project's CLAUDE.md and commit it."],
    ["Split the rules into files by topic in ~/.claude/rules/.", "Put the rules in a skill that the colleague starts before naming something.", "Add a CLAUDE.md with the rules to the subdirectory in which the colleague works."],
    "User-level files, including ~/.claude/rules/, are personal and not in version control. A subdirectory file would only cover part of the project."),
"3.2": ("The team's skill /check-licences writes thousands of lines into the conversation. Afterwards Claude forgets earlier decisions. The result itself is a short table. Which setting helps most?",
    ["context: fork in the frontmatter of the skill."],
    ["allowed-tools in the frontmatter of the skill, limited to Read and Grep.", "argument-hint in the frontmatter of the skill, so that developers name one module.", "disable-model-invocation: true in the frontmatter of the skill."],
    "With context: fork, the skill runs in its own subagent context. Only the result returns to the conversation."),
"3.3": ("SQL migration files are in the folders of 12 services. The same conventions apply to all of them, and to no other files. What is the easiest to maintain?",
    ["One file in .claude/rules/ with paths: [\"**/migrations/*.sql\"]."],
    ["An @import of one conventions file in the CLAUDE.md of each of the 12 services.", "A section \"SQL migrations\" with its own heading in the CLAUDE.md at the root.", "A skill with the conventions that Claude loads when it considers it useful."],
    "A path rule loads only for matching files, wherever they are. Imports would have to be maintained in 12 places and load for all files of a service. The root file is always loaded."),
"3.4": ("For which TWO tasks is plan mode the better start?",
    ["Replacing the message queue library that 38 files use.", "Deciding between two ways of splitting up the billing module, and carrying it out."],
    ["Correcting a typo in an error message that customers see in the checkout dialog.", "Adding a null check in the one function that the stack trace of a crash names.", "Adding a date check to a form, with the rule given in the ticket."],
    "Plan mode is for many files, several possible solutions or architecture questions. Small, clear changes can be made directly."),
"3.5": ("A review finds three problems in a cache: key format, expiry time and invalidation. Each depends on the others. When Claude fixes one after another, each fix breaks the previous one. What should you do?",
    ["Describe all three problems and how they are connected in one message."],
    ["Fix the three one after another and run the tests after each fix.", "Give Claude two examples of input and expected output for each problem.", "Start a separate session for each problem and merge the three results."],
    "Problems that affect each other belong in one message. Independent problems can be fixed one by one."),
"3.6": ("A CI job lets Claude review every push to a pull request. After the fifth push, the same 12 comments appear for the fifth time. Which change solves this?",
    ["Give the job its earlier findings, and ask it to report only new or still open ones."],
    ["Run each review in a fresh session, without the history of how the code was written.", "Let the job return JSON with a fixed schema, so that a script can post the comments.", "Describe the review criteria in CLAUDE.md, so that every run uses the same ones."],
    "Each run starts without memory. With the earlier findings in the prompt, it can leave out what has already been reported. The other options are good practice, but they don't stop repeated comments."),
"4.1": ("Developers dismiss 70% of an automatic review's comments on naming, but only 5% of those on security. By now many ignore all comments. Trust has to recover quickly. What should the team do first?",
    ["Switch off the naming category for now and work on its criteria."],
    ["Define the severity levels for both categories, with a code example for each level.", "Show only comments for which the model reports high confidence.", "Give the security comments a separate label, and leave both categories as they are."],
    "One noisy category costs trust in the good ones. Switching it off works at once, and its criteria can be improved without pressure. Self-reported confidence is not a reliable filter."),
"4.2": ("An extraction must turn informal amounts such as \"a couple of pallets\" or \"approx. 2 dz\" into numbers. The detailed instructions are correct, but the results vary. What is the most effective next step?",
    ["Add two to four examples of such amounts, with the right result and the reason."],
    ["Add a rule for each informal expression that has appeared so far.", "Make the amount nullable and send unclear documents to a person.", "Return the validation error to the model and let it try again."],
    "When instructions alone give inconsistent results, a few examples of the unclear cases show how to decide, also for expressions that are not on any list."),
"4.3": ("A system receives invoices, delivery notes and contracts. There is one extraction tool per type, and the type is not known in advance. Sometimes the model answers in plain text. Which setting guarantees a tool call and leaves the choice to the model?",
    ["tool_choice: {\"type\": \"any\"}"],
    ["tool_choice: {\"type\": \"auto\"}", "tool_choice: {\"type\": \"tool\", \"name\": \"extract_invoice\"}", "tool_choice: {\"type\": \"none\"}"],
    "\"any\" requires a call but not a specific tool. (Today: several new models reject \"any\" and \"tool\". See Section 3 of the notebook.)"),
"4.4": ("In 5% of documents the field tax_id fails validation. The document simply doesn't contain the number. After three retries with the error message, the model returns invented numbers. What is the right design?",
    ["Allow null for the field, skip the retry in this case and send the document to a person if the number is required."],
    ["Send the document, the failed extraction and the exact error with each retry.", "Add two examples of documents that have the tax number in an unusual place.", "Add a second pass in which a new instance searches for the number."],
    "A retry with the exact error helps with a wrong format, not with missing information. A required field without a way out invites invention."),
"4.5": ("Results must be ready 36 hours after a document arrives. A batch can take up to 24 hours, and your own processing afterwards takes 2 hours. What is the longest interval between two batch submissions that still guarantees the deadline?",
    ["10 hours"],
    ["12 hours", "24 hours", "34 hours"],
    "Worst case: a document just misses a submission and waits one interval, then 24 hours, then 2 hours. 36 - 24 - 2 = 10."),
"4.6": ("Claude writes a module and then reviews it in the same session, with the instruction to be critical. It finds nothing. An external test finds two errors in the logic. Which change is most effective?",
    ["Let a new instance review the code, with the requirements but without the history of its creation."],
    ["Split the review into one pass per file and one pass across all files.", "Let the session state its confidence for each part and check the lowest ones.", "Raise the effort level for the review in the same session."],
    "The session still has its own reasons in the context and hardly questions them. Passes per file help with large changes, but it would still be the same reviewer."),
"5.1": ("In a long support conversation, older messages are summarised. Later the agent says \"a refund of around 200 dollars soon\". The customer had been promised $187.40 by 14 March. What prevents this?",
    ["Keep amounts, dates and promises in a separate block that is sent with every request and never summarised."],
    ["Put the summary at the beginning of the prompt and the current question at the end.", "Remove fields that are not needed from the tool results before they enter the context.", "Summarise later, when the context is almost full."],
    "Summaries make exact values vague. A block of case facts outside the summary keeps them word for word."),
"5.2": ("A customer calls about a contract. The search by name returns two people with the same name, one of whom has an open contract. What should the agent do?",
    ["Ask for another detail, such as the customer number or postcode."],
    ["Continue with the person who has the open contract, and mention this assumption in the answer.", "Pass the case to a person, with a structured summary of both records.", "Tell the customer that no unique record exists and that the contract cannot be found."],
    "With several matches, ask for another identifier. A guess can expose someone else's data, even if you mention it. A person isn't needed yet."),
"5.3": ("A subagent searches five patent databases. Two still time out after its own retries; three gave results. What should it return to the coordinator?",
    ["The results of the three, plus which two failed, why, what was tried and possible alternatives."],
    ["The results of the three, marked as successful, so that the synthesis can start.", "The error \"timeout\" with retryable: true, so that the coordinator repeats the whole search.", "Nothing yet; it should keep trying until all five databases have answered."],
    "The coordinator can only decide sensibly if it knows the partial result and the gap. Repeating the whole search wastes three good results."),
"5.4": ("Claude has been exploring a large codebase for two hours. It now talks about \"typical controller classes\" instead of the classes it found earlier. Which TWO measures help?",
    ["Write key findings to a notes file and read it again for later questions.", "Let subagents do extensive searches and return only a summary."],
    ["Fork the session at this point and continue in the copy.", "Let a second session review the answers of the first one.", "Put the most important source files at the beginning of the context again."],
    "The context is full of search results, and details get lost. Notes outside the context and separate subagents counteract this."),
"5.5": ("An extraction system reaches 96% accuracy overall. The team wants to stop human review for all results with high confidence. What has to happen first?",
    ["Check the accuracy for each document type and field, with a labelled sample."],
    ["Check the accuracy of the results with low confidence, because errors collect there.", "Compare the overall accuracy with that of the human reviewers.", "Let a second model confirm the results with high confidence."],
    "A good average can hide a weak document type or field. Reviewing only results with low confidence misses exactly the errors that would no longer be checked."),
"5.6": ("Two reliable reports give the size of a market as $4.1 billion and $5.3 billion. The first uses data from 2024, the second from 2026. Both are correct for their year. How should the synthesis present this?",
    ["State both values with source and year, and point out that the dates explain the difference."],
    ["State the newer value, and name the older report as a further source.", "State both values, mark them as contradictory and recommend more research.", "State a range of $4.1 to $5.3 billion and name both sources at the end."],
    "Different dates are often not a contradiction. Each value needs its source and year next to it, so that readers can judge for themselves."),
}


def _build() -> dict:
    out = {}
    for i, (task, (q, right, wrong, why)) in enumerate(_RAW.items()):
        opts = [(t, True) for t in right] + [(t, False) for t in wrong]
        random.Random(100 + i).shuffle(opts)
        letters = "ABCDE"[:len(opts)]
        out[task] = {"question": q, "options": dict(zip(letters, [t for t, _ in opts])), "key": "".join(l for l, (_, ok) in zip(letters, opts) if ok), "why": why}
    return out


ITEMS = _build()


def paper(domain: Optional[int] = None) -> str:
    out = []
    for t, it in ITEMS.items():
        if domain in (None, int(t[0])):
            out.append(f"{t}  {it['question']}\n" + "\n".join(f"     {k}. {v}" for k, v in it["options"].items()))
    return "\n\n".join(out)


def _norm(a: str) -> str:
    return "".join(sorted(set(c for c in a.upper() if c in "ABCDE")))


def score(answers: dict) -> list[dict]:
    rows = []
    for d, name in DOMAINS.items():
        ts = [t for t in ITEMS if int(t[0]) == d]
        done = [t for t in ts if _norm(answers.get(t, ""))]
        right = sum(_norm(answers[t]) == ITEMS[t]["key"] for t in done)
        rows.append({"domain": f"{d}. {name}", "exam weight": f"{WEIGHTS[d]}%", "questions": len(ts), "answered": len(done), "right": right,
                     "share right": f"{right / len(ts):.0%}" if len(done) == len(ts) else "not finished"})
    return rows


def weighted(answers: dict) -> Optional[float]:
    """Share of right answers, weighted like the exam. Not the exam's scaled score."""
    if any(not _norm(answers.get(t, "")) for t in ITEMS):
        return None
    return sum(WEIGHTS[d] / 100 * sum(_norm(answers[t]) == ITEMS[t]["key"] for t in ITEMS if int(t[0]) == d) / sum(int(t[0]) == d for t in ITEMS) for d in DOMAINS)


def review(answers: dict) -> str:
    """Explains only questions that you answered wrongly, with the notebook to reread."""
    out = []
    for t, it in ITEMS.items():
        a = _norm(answers.get(t, ""))
        if a and a != it["key"]:
            out.append(f"{t} {TASKS[t][0]}: you chose {a}, right is {it['key']}.\n    {it['why']}\n    Reread: {', '.join(TASKS[t][1])}")
    return "\n".join(out) or "Nothing to review (no wrong answers among those given)."


_T = {"type": "object", "additionalProperties": False, "required": ["answers"], "properties": {"answers": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["id", "letters"], "properties": {"id": {"type": "string"}, "letters": {"type": "string"}}}}}}


def model_takes_test(client: Any, model: str, with_question: bool = True) -> dict:
    """with_question=False: only the options. A high score then means that the options give the answer away."""
    from archkit.adr import _json_call
    parts = []
    for t, it in ITEMS.items():
        head = it["question"] if with_question else f"(question hidden; {len(it['key'])} right option(s))"
        parts.append(f"{t} {head}\n" + "\n".join(f"{k}. {v}" for k, v in it["options"].items()))
    out, cost, stop = _json_call(client, model, "Answer this multiple-choice test about building with Claude. Give the letter, or two letters where the question asks for TWO.",
                                 "\n\n".join(parts), _T, 6000)
    return {"model": model, "with question": with_question, "answers": {a["id"]: a["letters"] for a in (out or {"answers": []})["answers"]}, "stop": stop, "cost": cost}
