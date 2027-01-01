"""Build the editable PRAgent pitch. Run with Python, Pillow and python-pptx from any directory."""

from __future__ import annotations

import argparse
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from pptx import Presentation
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.util import Inches

from artwork import DEMO, PORTRAITS, prepare_images, streams
from deck_style import (
    ASSETS, CENTER, CONTENT_W, DEEP, DOCS, END, FONT_TITLE, FOREST, GREEN, GREY, HERE, INK, LAYOUT_CONTENT,
    LAYOUT_TITLE, LIME, MARGIN_L, MINT, PALE, PAPER, RIGHT, RULE, SLIDE_W, TEAL, WHITE,
    add_content_slide, add_picture_fit, add_rect, add_rule, add_speaker_notes, branch_mark,
    circle, footers, group, icon, label, line, new_deck, rgb, text, update_properties,
)


def bookend(prs, *, closing=False):
    index = LAYOUT_CONTENT if closing else LAYOUT_TITLE
    slide = prs.slides.add_slide(prs.slide_layouts[index])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = rgb(FOREST)
    src = BytesIO()
    illustration = streams(closing=closing)
    illustration.save(src, format="PNG")
    width = 6.8 * illustration.width / illustration.height
    art = slide.shapes.add_picture(src, Inches(SLIDE_W - width), 0, Inches(width), Inches(6.8))
    art.name = "Feedback loop" if closing else "Two streams of code changes converge in a review comment"
    art._element.nvPicPr.cNvPr.set("descr", art.name)
    branch_mark(slide, MARGIN_L, 0.55, 0.32, LIME)
    return slide


def cover(prs):
    slide = bookend(prs)
    x = SLIDE_W - 6.5
    for dx, y, plus in [(1.67, 2.10, True), (5.17, 2.08, False)]:
        with group(slide, "Added lines" if plus else "Removed lines"):
            circle(slide, x + dx, y, 0.59, FOREST, line=MINT, weight=1.3)
            line(slide, x + dx - 0.11, y, x + dx + 0.11, y, WHITE, 2)
            if plus:
                line(slide, x + dx, y - 0.11, x + dx, y + 0.11, WHITE, 2)
    with group(slide, "Review comment"):
        cx, cy = x + 3.2, 3.84
        circle(slide, cx, cy, 1.48, FOREST, line=MINT, weight=0.7)
        circle(slide, cx, cy, 1.23, LIME)
        add_rect(slide, cx - 0.29, cy - 0.23, 0.58, 0.39, FOREST, radius=0.085)
        line(slide, cx - 0.18, cy + 0.13, cx - 0.18, cy + 0.26, FOREST, 2.6)
        line(slide, cx - 0.18, cy + 0.26, cx - 0.05, cy + 0.14, FOREST, 2.6)
        add_rule(slide, cx - 0.16, cy - 0.087, 0.32, LIME, 1.9)
        add_rule(slide, cx - 0.16, cy + 0.017, 0.21, LIME, 1.9)
    label(slide, "AI-assisted code review", 1.1, 0.56, 6, colour=MINT, size=12)
    text(slide, "PRAgent", 0.55, 1.62, 6.7, 1.52, 79, WHITE, bold=True, ph=0)
    text(slide, "Your rules. Your call.", 0.595, 3.28, 6.7, 0.76, 35, LIME, face=FONT_TITLE, tracking=-0.6, ph=1)
    text(slide, "PRAgent checks GitHub pull requests against your\nteam’s rules and drafts feedback you can edit.",
         MARGIN_L, 4.36, 6.57, 0.88, 18.3, "ECF8F3", leading=1.32)
    add_speaker_notes(
        slide,
        "Start with a repository administrator opening a pull request. What changed, which team rules apply, "
        "and what should the author hear back?",
        "PRAgent is a local web app. It assists with that first pass, but it cannot post a comment or merge code.",
    )


def developers(prs):
    slide = add_content_slide(prs, "Meet the developers", "The data scientists behind PRAgent")
    profiles = [
        ("Arya Chakraborty", "arya.png",
         "Explores how language models can explain\ncode changes in plain English.",
         "Natural language processing    /    Python"),
        ("Tamal", "tamal.png",
         "Designs tests that show where model outputs\nneed a closer look from a reviewer.",
         "Model evaluation    /    Data quality"),
    ]
    gap = 0.32
    w = (CONTENT_W - gap) / 2
    for index, (name, photo, bio, areas) in enumerate(profiles):
        x = MARGIN_L + index * (w + gap)
        cx = x + w / 2
        with group(slide, f"Editable profile: {name}"):
            add_rect(slide, x, 2.56, w, 3.88, PAPER, radius=0.1, name="Profile backdrop")
            circle(slide, cx, 2.64, 2.18, WHITE, line=GREEN, weight=1, name="Portrait frame")
            add_picture_fit(slide, PORTRAITS / photo, cx - 1.05, 1.59, 2.1, 2.1,
                            f"{name}. Developer portrait", portrait=True)
            text(slide, name, x, 3.85, w, 0.45, 23, DEEP, bold=True, align=CENTER, tracking=-0.4)
            text(slide, "Data Scientist", x, 4.36, w, 0.3, 15, GREEN, face=FONT_TITLE, align=CENTER)
            text(slide, bio, x + 0.16, 4.91, w - 0.32, 0.62, 15.5, INK, align=CENTER, name=f"{name}: draft bio")
            add_rule(slide, x + 0.46, 5.79, w - 0.92)
            text(slide, areas, x + 0.16, 5.95, w - 0.32, 0.31, 13.8, TEAL, face=FONT_TITLE,
                 align=CENTER, name=f"{name}: draft expertise")
    text(slide, "Biographies and areas of expertise are illustrative.", MARGIN_L, 6.54, CONTENT_W,
         0.24, 10.8, GREY, align=END)
    add_speaker_notes(
        slide,
        "Introduce Arya Chakraborty and Tamal, the data scientists behind PRAgent. The product connects "
        "two questions: can a reviewer understand the change, and can they check the evidence?",
        "Presenter note: names and roles were supplied. The short biographies and expertise are editable "
        "drafts, not confirmed credentials or a statement of who implemented each feature.",
    )


def problem(prs):
    slide = add_content_slide(prs, "The business problem", "The change is visible. The missing test is not.")
    with group(slide, "TicketDesk example: an added route and an absent test"):
        add_rect(slide, MARGIN_L, 1.64, 4.55, 4.94, FOREST, radius=0.1)
        label(slide, "TicketDesk example", 0.99, 1.95, 3.7, colour=MINT)
        line(slide, 2.26, 3.03, 3.46, 3.03, MINT, 1.5, dashed=True)
        add_rect(slide, 1.33, 2.48, 0.93, 1.09, PALE, radius=0.08, name="Changed file")
        for y, w in [(2.75, 0.53), (2.94, 0.39), (3.13, 0.27)]:
            add_rule(slide, 1.51, y, w, GREEN, 2.1)
        circle(slide, 2.19, 3.43, 0.48, LIME, line=FOREST, weight=2.5)
        line(slide, 2.09, 3.43, 2.29, 3.43, DEEP, 1.8)
        line(slide, 2.19, 3.33, 2.19, 3.53, DEEP, 1.8)
        add_rect(slide, 3.46, 2.48, 0.93, 1.09, line=MINT, weight=1.6, radius=0.08,
                 dashed=True, name="Missing test file")
        text(slide, "?", 3.49, 2.64, 0.87, 0.68, 32, MINT, face=FONT_TITLE, align=CENTER)
        text(slide, "A new API route accepts\nrequests to delete tickets.", 0.97, 3.91, 3.99, 0.85,
             21.5, WHITE, bold=True, tracking=-0.32)
        add_rule(slide, 0.99, 5.02, 3.81, "467F6D")
        label(slide, "Team rule", 0.99, 5.2, 3, colour=LIME, size=10.5)
        text(slide, "“A new route ships with a test\nin the same PR.”", 0.99, 5.6, 3.88, 0.68, 16.2, WHITE)

    issues = [
        ("Context takes time", "Reviewers read individual file changes to work out\nwhat the author intended."),
        ("Checks can vary", "If reviewers rely on memory, one may spot the missing\ntest while another overlooks it."),
        ("Vague feedback can delay a fix",
         "Without a line reference or a suggested fix, the author\nmay have to ask what needs to change."),
    ]
    line(slide, 5.78, 1.97, 5.78, 4.69, "96CAB4", 1.5)
    for i, (title, body) in enumerate(issues):
        y = 1.73 + i * 1.36
        with group(slide, title):
            circle(slide, 5.78, y + 0.225, 0.205, WHITE, line=GREEN, weight=1.5)
            circle(slide, 5.78, y + 0.225, 0.09, GREEN)
            text(slide, title, 6.09, y, 6.6, 0.41, 18.8, DEEP, bold=True, tracking=-0.18)
            text(slide, body, 6.09, y + 0.47, 6.6, 0.61, 15, GREY)
    add_rect(slide, 5.63, 5.86, RIGHT - 5.63, 0.72, PALE, radius=0.05)
    text(slide, "Show the change, the rule and the missing test together.", 5.8, 6.01,
         RIGHT - 5.97, 0.38, 15.2, DEEP, face=FONT_TITLE, align=CENTER)
    add_speaker_notes(
        slide,
        "A pull request (PR) proposes code changes. In the TicketDesk example the author adds a route "
        "for deleting a ticket, but no test file changes. The repository’s example rule requires a test.",
        "The missing file is the point: the reviewer must connect a visible edit to an obligation outside that edit. "
        "Time, variation and extra clarification are plausible costs, not measured outcomes at a customer.",
    )


def engineering(prs, stats):
    slide = add_content_slide(prs, "Development challenges", "PRAgent checks the evidence and flags gaps")
    rows = [
        ("The pull request edits\nits own rules.",
         "Read RULES.yaml from the target\nbranch, not the proposed change.",
         "The existing review standard\nstill applies."),
        ("The model cites\nthe wrong line.",
         "Match the rule, file and quoted\ncode to a line the PR adds.",
         "PRAgent fixes the line number\nor drops an unsupported claim."),
        ("An AI provider stops\nresponding.",
         "Retry unfinished work and list\nany rules left unchecked.",
         "An incomplete check cannot\nproduce a passing verdict."),
    ]
    add_rect(slide, 4.11, 1.65, 4.37, 3.89, PALE, radius=0.06, name="Engineering response column")
    for title, x, w in (("Challenge", 0.72, 3.05), ("Engineering response", 4.37, 3.96),
                        ("Outcome", 8.96, 3.69)):
        label(slide, title, x, 1.82, w)
    for i, (challenge, approach, outcome) in enumerate(rows):
        y = 2.25 + i * 1.095
        add_rule(slide, MARGIN_L, y, CONTENT_W, "BDD6CA" if i == 0 else RULE)
        with group(slide, "Risk: " + " ".join(challenge.splitlines())):
            text(slide, challenge, 0.72, y + 0.19, 2.93, 0.7, 16, INK, face=FONT_TITLE)
            text(slide, approach, 4.37, y + 0.19, 3.96, 0.7, 15.2, DEEP, face=FONT_TITLE)
            text(slide, outcome, 8.96, y + 0.19, 3.78, 0.7, 15.1, INK)
            for start in (3.62, 8.53):
                line(slide, start, y + 0.54, start + 0.29, y + 0.54, GREEN, 1.8, arrow="end")
    cases = stats["cases"]
    reasons = sorted(reason for case in cases for reason in case["dropped"])
    if reasons != ["duplicate", "line_not_added", "quote_mismatch"]:
        raise ValueError("TicketDesk exclusions changed. Revisit the replay explanation.")
    with group(slide, "Offline evidence"):
        add_rect(slide, MARGIN_L, 5.79, CONTENT_W, 0.94, FOREST, radius=0.065)
        text(slide, f"{len(reasons)} claims filtered out", 0.88, 5.88, 3.66, 0.4, 19.5, LIME, bold=True)
        text(slide, f"TicketDesk  /  {len(cases)} scripted AI reviews", 0.89, 6.32, 3.71, 0.26, 12.1, WHITE)
        line(slide, 4.48, 5.97, 4.48, 6.55, "5F9584", 0.8)
        text(slide, "PRAgent dropped a duplicate, a claim about an unchanged line\nand a quote that did not match the code.",
             4.77, 5.92, 7.77, 0.64, 14.9, WHITE)
    add_speaker_notes(
        slide,
        "The reviewer needs to know both what PRAgent found and what it could not check. A confirmed high or "
        "critical issue still leads to Changes needed. Otherwise unfinished rules can produce Partly checked.",
        f"In the offline TicketDesk run, {len(cases)} recorded cases matched their expected findings. "
        f"{stats['skipped']} case had no pull request and was skipped. The scripted model deliberately introduced "
        "bad claims. This tests the filtering logic, not the accuracy of a live AI model.",
        "A wrong line number can be corrected if the quote matches exactly one new line. In the second "
        "replay, PRAgent rejected a mismatched quote and returned Needs your check rather than a pass.",
    )


def architecture(prs):
    slide = add_content_slide(prs, "Technical architecture", "AI proposes findings. Code determines the verdict.")
    with group(slide, "Review flow and connected services"):
        add_rect(slide, 2.52, 1.68, 8.29, 2.47, FOREST, radius=0.095, name="PRAgent process")
        label(slide, "PRAgent  /  Python web app served by Waitress", 2.6, 1.88, 8.13,
              colour=MINT, size=10.8, align=CENTER)
        add_rule(slide, 2.8, 2.36, 7.73, "498170")
        for cx, glyph, title, detail in (
            (1.35, "Browser", "Reviewer", "Selects a PR\nin the browser"),
            (11.98, "Comment", "Feedback", "Findings and\nan editable draft"),
        ):
            with group(slide, title):
                icon(slide, glyph, cx, 2.34, 0.66)
                text(slide, title, cx - 0.93, 2.76, 1.86, 0.37, 17.2, DEEP, bold=True, align=CENTER)
                text(slide, detail, cx - 0.97, 3.27, 1.94, 0.58, 13.8, GREY, align=CENTER)
        for x in (2.04, 10.88):
            line(slide, x, 2.95, x + 0.4, 2.95, GREEN, 1.9, arrow="end")
        for x in (5.03, 7.88):
            line(slide, x, 2.95, x + 0.42, 2.95, MINT, 1.7, arrow="end")
        stages = [
            (3.84, "Flask API", "Queues a background\nreview job.", "GitHub REST API", "PR changes and base rules", "end"),
            (SLIDE_W / 2, "Rule checks", "Runs automatic checks,\nthen parallel AI tasks.", "AI providers", "Lead and worker models", "both"),
            (9.49, "Verification", "Checks quoted lines\nand sets the verdict.", "SQLite", "User reviews and decisions", "both"),
        ]
        for cx, title, body, service, exchange, direction in stages:
            with group(slide, f"{title}: {service}"):
                text(slide, title, cx - 1.12, 2.75, 2.24, 0.39, 17.7, WHITE, bold=True, align=CENTER)
                text(slide, body, cx - 1.31, 3.27, 2.62, 0.59, 13.9, "E7F7EE", align=CENTER)
                line(slide, cx, 4.73, cx, 4.18, GREEN, 1.65, arrow=direction, name=f"Data: {exchange}")
                add_rect(slide, cx - 1.315, 4.76, 2.63, 1.05, PALE, radius=0.06, name=service)
                text(slide, service, cx - 1.29, 4.9, 2.58, 0.32, 15.3, DEEP, bold=True, align=CENTER)
                text(slide, exchange, cx - 1.29, 5.32, 2.58, 0.29, 12.8, INK, align=CENTER)
    text(slide, "The same evidence checks apply whichever AI provider handles the review.",
         MARGIN_L, 6.18, CONTENT_W, 0.41, 16.1, TEAL, face=FONT_TITLE, align=CENTER)
    add_speaker_notes(
        slide,
        "The JavaScript interface calls a Flask JSON API. Waitress serves both in one Python process. "
        "A job reads the GitHub diff and the target branch’s RULES.yaml. The browser polls for updates.",
        "Owner-defined checks run first. A lead model plans the work, workers check rules in parallel with "
        "read-only tools, and the lead can reassess AI-only findings. Python validates evidence and assigns "
        "the advisory verdict from severity and coverage. SQLite stores reviews and decisions by user.",
        "GitHub is read-only here. A local app does not mean local inference: configured providers can receive "
        "code. Use approved providers and repositories. In-memory sessions and jobs limit deployment to one "
        "process per database. Without valid rules, the app can summarize but cannot run the rule review.",
    )


def solution(prs, example):
    slide = add_content_slide(prs, "PRAgent in use", "A missing test becomes a specific request for the author")
    rule = "TEST-001"
    number = example["rule_lines"][rule]
    with group(slide, "TicketDesk: screenshot and replay context"):
        add_rect(slide, MARGIN_L, 1.73, 7.89, 4.87, PAPER, line=RULE, weight=0.7, radius=0.1)
        label(slide, f"TicketDesk  /  Pull request #{example['pr']}", 0.9, 2.02, 4.7, size=10.6)
        text(slide, example["verdict"], 5.7, 1.99, 2.48, 0.34, 14, DEEP, face=FONT_TITLE, align=END)
        add_picture_fit(slide, DEMO, 0.86, 2.65, 7.41, 2.59,
                        f"PRAgent finding {rule}. The route at line {number} needs a test in the same pull request.")
        text(slide, f"One of {len(example['rule_lines'])} findings in the offline replay", 0.91, 5.57,
             7.2, 0.35, 15.4, DEEP, face=FONT_TITLE)
        text(slide, "Actual PRAgent screen with recorded GitHub data and scripted AI responses.",
             0.91, 6.02, 7.29, 0.29, 12.4, GREY)
    actions = [
        ("Understand the change", "Open a pull request to read a\nplain-English summary of the edits."),
        ("Inspect the evidence", f"PRAgent points to line {number} and\nsuggests a file for the missing test."),
        ("Choose what to send", "Dismiss a false alarm or edit the\nMarkdown draft. You decide what\nto paste into GitHub."),
    ]
    for i, (title, body) in enumerate(actions):
        y = 1.79 + 1.64 * i
        with group(slide, title):
            text(slide, title, 8.95, y, 3.78, 0.41, 18.3, DEEP, bold=True, tracking=-0.25)
            h = 0.3 * len(body.splitlines())
            text(slide, body, 8.95, y + 0.49, 3.78, h, 14.8, GREY)
        if i < 2:
            add_rule(slide, 8.95, y + 1.48, RIGHT - 8.95)
    add_speaker_notes(
        slide,
        "After signing in to GitHub and enabling a model, choose a repository and open a pull request. "
        "The page offers a summary, a rule checklist, review activity and a Markdown draft.",
        f"This is the real finding card for {rule} in TicketDesk PR #{example['pr']}. It cites the new route "
        f"at line {number}, explains the missing test and suggests a test file. This is one finding, not the "
        "sole reason for the overall verdict. The data and model responses came from the project’s offline fixtures.",
        "Reviewers can dismiss or restore a finding, edit and copy the comment, and save a decision inside "
        "PRAgent. Posting or merging is a separate action in GitHub.",
    )


def value(prs):
    slide = add_content_slide(prs, "Potential business value", "Can reviewers save time and still catch rule violations?")
    pillars = [
        ("Clock", "Less preparation",
         "Reviewers could spend less time\nsummarizing changes and drafting\nroutine feedback.",
         "Median active review time\nper pull request"),
        ("Checklist", "Consistent checks",
         "A shared set of rules could help\nreviewers reach the same conclusion\nabout a change.",
         "Reviewer agreement on\nwhich rules a change violates"),
        ("Comment", "Clearer feedback",
         "A cited line and a suggested fix\ncould help authors act without\nasking for more detail.",
         "Clarification requests\nper pull request"),
    ]
    gap = 0.44
    width = (CONTENT_W - 2 * gap) / 3
    for i, (kind, heading, detail, measure) in enumerate(pillars):
        x = MARGIN_L + i * (width + gap)
        with group(slide, heading):
            circle(slide, x + 0.36, 2.02, 0.74, PALE)
            icon(slide, kind, x + 0.36, 2.02, 0.41)
            text(slide, heading, x, 2.63, width, 0.45, 21.2, DEEP, bold=True, tracking=-0.4)
            text(slide, detail, x, 3.24, width, 0.92, 14.8, GREY)
            add_rule(slide, x, 4.42, width - 0.07, "9BC5B1", 1.2)
            label(slide, "Pilot measure", x, 4.61, width, size=10.6)
            text(slide, measure, x, 4.99, width, 0.59, 15.2, INK, face=FONT_TITLE)
    with group(slide, "Proposed pilot design"):
        add_rect(slide, MARGIN_L, 5.93, CONTENT_W, 0.82, PALE, radius=0.065)
        text(slide, "How to test it", 0.9, 6.13, 2.03, 0.37, 17, DEEP, bold=True)
        line(slide, 2.97, 6.11, 2.97, 6.56, "86BDA4", 1)
        text(slide, "Compare similar pull requests with and without PRAgent. Ask an independent reviewer\nto check for missed violations in both groups.",
             3.22, 6.02, 9.24, 0.6, 14.8, DEEP)
    add_speaker_notes(
        slide,
        "These are hypotheses and proposed measures. The offline test confirms workflow behavior, not "
        "time savings, cost reductions or model quality on production code.",
        "Use comparable changes in an approved repository. Balance change size and reviewer experience. "
        "Record active review minutes, agreement on the same rules and clarification requests from authors.",
        "Ask an independent reviewer to check both sets for missed violations so speed is not rewarded at "
        "the expense of quality. Keep the test suite and continuous integration in place.",
    )


def closing(prs):
    slide = bookend(prs, closing=True)
    label(slide, "PRAgent  /  Discussion", 1.1, 0.56, 6, colour=MINT, size=12)
    text(slide, "Automate the first pass.", 0.58, 1.73, 7.74, 0.91, 43, WHITE, bold=True,
         tracking=-0.85, ph=0, name="Closing statement")
    text(slide, "Keep the final say.", 0.58, 2.64, 7.66, 0.91, 43, LIME, bold=True, tracking=-0.85)
    text(slide, "PRAgent links each finding to the code that triggered it.\nIt never posts to GitHub or merges code.",
         MARGIN_L, 3.91, 7.19, 0.89, 18.4, "E7F7EE", leading=1.31)
    add_rule(slide, MARGIN_L, 5.36, 0.56, MINT, 2.1)
    text(slide, "Thank you. We welcome your questions and feedback.",
         MARGIN_L, 5.65, 7.94, 0.47, 17.3, WHITE, face=FONT_TITLE)
    add_speaker_notes(
        slide,
        "Invite a team to nominate an approved repository with written rules for a small comparison. "
        "Which part of today’s review takes the most time, and what evidence would justify wider use?",
        "Close on the boundary: written rules are not a guarantee of correctness. Tests, continuous integration "
        "and human judgment still matter. Thank the audience and invite feedback.",
    )


def build(*, render: bool = False) -> None:
    prepare_images()
    stats = json.loads((HERE / "stats.json").read_text(encoding="utf-8"))
    example = next(case for case in stats["cases"] if "TEST-001" in case["rule_lines"])
    prs = new_deck()
    cover(prs)
    developers(prs)
    problem(prs)
    engineering(prs, stats)
    architecture(prs)
    solution(prs, example)
    value(prs)
    closing(prs)
    footers(prs)
    update_properties(prs)
    if render:
        from render_qa import render_and_check

        with TemporaryDirectory(dir=HERE) as tmp:
            proof = Path(tmp) / "proof.pptx"
            prs.save(proof)
            thumbnail = render_and_check(proof, ASSETS / "previews")
            prs.part.package.part_related_by(RT.THUMBNAIL).blob = thumbnail
    output = DOCS / "project_pitch_deck.pptx"
    prs.save(output)
    saved = Presentation(output)
    if len(saved.slides) != 8 or not all(slide.notes_slide.notes_text_frame.text for slide in saved.slides):
        raise ValueError("The presentation must contain eight slides, each with speaker notes.")
    print(f"Built {len(saved.slides)} slides: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render", action="store_true", help="Validate with desktop PowerPoint and export PNG previews")
    build(render=parser.parse_args().render)
