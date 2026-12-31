"""An agreement that gives up a right (arbitration, a jury trial) is the person's to sign: the desk never types their
name, a signature or initials under one, nor presses a button that agrees to it by going on (Michaels' arbitration
agreement, signed and sent on by the live check, Dec 25 2026)."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading

import pytest
import yaml
from job_apply import config, pipeline
from job_apply.pipeline import Applier
from job_apply.review_check import going_on_agrees, sending_takes, signs_away
from test_pipeline import run, state, until

SAYS = "You and Example Fab agree that any dispute between you shall be resolved exclusively by final and binding " \
       "arbitration."
JURY = "By signing below you waive your right to a jury trial and to bring a class action."
TEXT = f"<p>{SAYS}</p><p>{JURY}</p>"
TITLE = "Mutual Arbitration Agreement - Applicant"


def name_box(label: str, more: str = "") -> str:
    key = label.split()[0].lower().strip("*")
    return f'<label for="{key}">{label}</label><input id="{key}" name="{key}" required {more}>'


def boxes(*labels: str) -> list[dict]:
    return [{"id": str(n), "label": label, "kind": "text", "value": ""} for n, label in enumerate(labels)]


# ------------------------------------------------------------------ the reader alone
@pytest.mark.parametrize("words, labels, theirs", [
    (f"{TITLE}\n{SAYS}\n{JURY}\nYour Name*", ["Your Name*"], "0"),
    (f"{SAYS}\n{JURY}\nElectronic Signature*", ["Electronic Signature*"], "0"),
    (f"{SAYS}\n{JURY}\nInitials", ["Initials"], "0"),
    (f"{SAYS}\n{JURY}\nFull Legal Name*\nToday's Date*", ["Full Legal Name*", "Today's Date*"], "01"),
    (f"{SAYS}\n{JURY}\nToday's Date*\nYour Name*", ["Today's Date*", "Your Name*"], "01"),
    # (the agreement only linked, or named: its name says what's signed)
    (f"{TITLE}\nPlease read the attached agreement and type your name to go on.\nYour Name*", ["Your Name*"], "0"),
    ("Please read the Mutual Arbitration Agreement and sign.\nSignature", ["Signature"], "0"),
    # (every signature after it on the page: the person signs that page, and what a later one takes in, "all of the
    # above", can't be told for certain)
    (f"{SAYS}\n{JURY}\nSignature\nDate\nI certify that my answers are true.\nSignature\nDate",
     ["Signature", "Date", "Signature", "Date"], "0123"),
])
def test_a_name_that_signs_away_a_right_is_the_persons(words, labels, theirs):
    found = signs_away(words, boxes(*labels), headings=[TITLE] if words.startswith(TITLE) else [])
    assert "".join(sorted(found)) == theirs, found
    assert all(found.values())


@pytest.mark.parametrize("words, labels", [
    ("I understand that employment is at will.\nSignature\nDate", ["Signature", "Date"]),
    ("I certify that the information above is true and complete.\nSignature\nDate", ["Signature", "Date"]),
    ("Our Terms of Use, which hold an arbitration clause, apply to this site.\nI certify that the information is "
     "true.\nSignature", ["Signature"]),
    # (EMD's form: a question that names such an agreement is asked, not signed)
    ("Are you currently subject to a non-compete or employment agreement with another employer?*\nTyped Signature*\n"
     "Date*", ["Typed Signature*", "Date*"]),
    ("Jury Duty Leave Policy\nWill you need leave?\nYour Name", ["Your Name"]),
])
def test_an_ordinary_signature_is_still_the_desks(words, labels):
    assert signs_away(words, boxes(*labels), headings=[words.split("\n")[0]]) == {}


def test_a_full_name_asked_as_a_detail_is_no_signature():
    """The person's name on a contact form, on a page whose agreement is a tick of its own, or that applying takes."""
    form = [*boxes("Full Name"), {"id": "e", "label": "Email", "kind": "email", "value": ""},
            {"id": "p", "label": "Phone", "kind": "text", "value": ""}]
    assert signs_away("By applying you agree to binding arbitration.\nFull Name\nEmail\nPhone", form) == {}
    ticked = [*form[:2], {"id": "t", "label": "I agree", "kind": "checkbox", "value": False}]
    assert signs_away(f"Full Name\nEmail\nAcknowledgment\n{SAYS}\n{JURY}\nI agree", ticked) == {}


def test_an_agreement_in_a_frame_of_its_own_is_read_too():
    assert list(signs_away("Please read this.\nSignature", boxes("Signature"), apart=[f"{SAYS}\n{JURY}"])) == ["0"]


TRUE = "I certify that the information in this application is true and complete."
BELOW = f"{SAYS}\n{JURY}\n"


def held(words: str, *labels: str, **more) -> str:
    """The boxes of a page of these words, the labels under them, that are the person's: their places, in order."""
    return "".join(sorted(signs_away("\n".join([words.rstrip("\n"), *labels]), boxes(*labels), **more)))


@pytest.mark.parametrize("label", [
    "eSignature*", "Full Name (First Middle Last)*", "Full name (first and last)", "Full Legal Name (Typed)",
    "Full name confirmation", "Applicant\u2019s Name*", "Applicant Name (First, Last)*", "Name (First and Last)*",
    "Please provide your full legal name*", "Acknowledged by*", "Print Name*", "Name of Applicant", "Signed by",
    "Type your name to sign", "Undersigned", "Candidate*",
])
def test_a_box_to_sign_is_known_by_whatever_name_it_goes(label):
    assert held(BELOW, label) == "0"
    assert held(BELOW, label, "Date*") == "01"
    assert held("I certify that my answers are true and complete.", label, "Date*") == ""


@pytest.mark.parametrize("labels, theirs", [
    (["First Name*", "Last Name*", "Date*"], "012"),
    (["Legal First Name*", "Legal Last Name*"], "01"),
    (["Full Name*", "Email*", "Date*"], "02"),  # (a name, an email and a date: a signature block)
    (["Your Name*", "ZIP code*", "Date*"], "02"),
    (["Email*", "Full Name*"], "1"),
    (["City*", "Your Name*"], "1"),
    (["Print Name*", "Signature*", "Date*"], "012"),  # (one block, whichever box of it stands first)
    (["Initials*", "Signature*"], "01"),
    (["Signature*", "Your Name*", "Date*"], "012"),
])
def test_every_box_of_the_block_that_signs_is_the_persons(labels, theirs):
    assert held(BELOW, *labels) == theirs


@pytest.mark.parametrize("heading", [
    "Employer and Applicant Arbitration Agreement", "Agreement Between Applicant and Employer", "Employer Copy",
    "Mutual Agreement to Arbitrate Claims - Applicant and Employer", "Employer's Obligations",
    "Agreement with Employer", "Applicant Information", "Your information", "Education and Employment Application",
])
def test_no_heading_takes_a_signature_off_the_agreement_above_it(heading):
    """The review of 23d09b1: a heading with "Employer" in it was taken for another person's section."""
    said = f"{SAYS}\n{heading}\n{JURY}"
    for label in ("Signature*", "Your Name*", "Full Name*"):
        assert held(said, label, "Date*", headings=[heading]) == "01", label
        assert held(f"{heading}\n{SAYS}\n{JURY}", label, "Date*", headings=[heading]) == "01", label
    legend = [{**b, "section": heading} for b in boxes("Signature*", "Date*")]
    assert sorted(signs_away(f"{BELOW}Signature*\nDate*", legend, headings=[heading])) == ["0", "1"]


@pytest.mark.parametrize("label", [
    "Full Name (First, Middle, Last, Suffix)*", "Full name as it appears on your state ID*",
    "Full name as shown on your resume*", "Signature (type your name as on your resume)*", "Acknowledgment*",
    "Please initial here*", "Job Applicant Name*", "Name as it appears on your job application*",
    "Applicant Name (no preferred names)*",
])
def test_a_note_in_its_label_makes_no_signature_a_detail(label):
    assert held(BELOW, label) == "0"
    assert held(BELOW, label, "Date*") == "01"


@pytest.mark.parametrize("heading", ["Applicant Information", "Your information", "Contact Information", "About You"])
def test_a_contact_heading_between_the_agreement_and_the_name_holds_the_name_alone(heading):
    assert held(f"{BELOW}{heading}", "Full Name*", "Email*", headings=[heading]) == "0"
    takes = "By entering your information below you agree to our Mutual Arbitration Agreement."
    assert held(takes, "Full Name*", "Email*") == "0"


def test_a_second_signature_after_the_agreements_is_the_persons_too():
    labels = ["Signature*", "Date*", "Your Signature*", "Date signed*"]
    text = f"{BELOW}Signature*\nDate*\nI have read, understand and agree to all of the above.\nYour Signature*\n" \
           "Date signed*"
    assert "".join(sorted(signs_away(text, boxes(*labels)))) == "0123"


@pytest.mark.parametrize("words", [
    "I agree to forever discharge Example Fab of all claims, known and unknown.",
    "All persons providing such information are hereby released from any liability.",
    "I will not hold Example Fab or my former employers responsible for what they say.",
    "I agree not to sue Example Fab, its owners or its agents over the use of this information.",
    "All claims must be brought in an individual capacity and not as a member of any class.",
    "I give up my right to go to court over any claim about my application.",
    "I agree that the Dispute Resolution Process is the only way to resolve any claim against Example Fab.",
    "I agree to the Alternative Dispute Resolution (ADR) Program of Example Fab.",
    "Acepto que toda disputa se resolver\u00e1 mediante arbitraje obligatorio.",
])
def test_a_waiver_in_other_words_is_the_persons_to_sign(words):
    assert held(words, "Signature*", "Date*") == "01"


@pytest.mark.parametrize("words", [
    "Employment is contingent on a background check and on signing our arbitration agreement.",
    "Candidates who receive an offer must sign our Mutual Arbitration Agreement.",
    "Offers of employment are contingent upon signing an arbitration agreement.",
    "Read about our arbitration policy for employees.",
    "You will draft class action pleadings, arbitration briefs and jury instructions for our clients.",
])
def test_a_postings_words_hold_no_contact_form(words):
    for labels in (["First Name*", "Last Name*", "Email*"], ["Full Name*", "Email*"]):
        assert held(words, *labels) == ""
        assert not going_on_agrees("\n".join([words, *labels]), boxes(*labels), "Continue")


@pytest.mark.parametrize("words", [
    "We use your data to establish, exercise or defend legal claims, in arbitration or in court.",
    "I have disclosed to Example Fab every non-compete agreement by which I am bound.",
    "If you have signed a non-compete agreement, please send us a copy.",
    "I am not bound by anything a non-compete or confidentiality agreement with my current employer covers.",
    "Example Fab does not retaliate against anyone who files a claim, joins a class action or takes part in one.",
    "We do not discharge or discriminate against applicants who discuss pay, file claims or join a collective action.",
    "This is a union position. Disputes over the contract may go to arbitration.",
])
def test_an_ordinary_notice_holds_no_signature(words):
    assert held(words, "Signature*", "Date*") == ""
    assert not going_on_agrees(f"{words}\nBy clicking Continue you acknowledge our Privacy Notice.", [], "Continue")


def test_the_date_of_an_ordinary_signature_above_the_agreement_stays_the_desks():
    labels = ["Signature*", "Date*", "Signature*", "Date*"]
    text = f"{TRUE}\nSignature*\nDate*\n{BELOW}Signature*\nDate*"
    assert "".join(sorted(signs_away(text, boxes(*labels)))) == "23"


@pytest.mark.parametrize("words", [
    "Read the Arbitration Agreement, then type your name.",
    "Please read our Mutual Arbitration Agreement before you go on.",
    "Mutual Arbitration Agreement",
    "Mutual Arbitration Agreement\nPlease read the document we sent you and type your name.",
    "As part of our hiring process every applicant must read, sign and return our Mutual Arbitration Agreement, which "
    "is linked here for you to look at and keep.",
    "By typing my name below, I agree to the Mutual Arbitration Agreement.",
])
def test_an_agreement_that_is_only_linked_is_signed_too(words):
    assert held(words, "Your Name*") == held(words, "Signature*") == "0"


def test_an_agreement_folded_shut_is_signed_too():
    assert held("Agreement", "Your Name*", apart=[f"{SAYS}\n{JURY}"]) == "0"
    assert held("Agreement", "City*", "Your Name*", apart=[f"{SAYS}\n{JURY}"]) == "1"


@pytest.mark.parametrize("words", [
    "I will not bring or join any class, collective or representative action against Example Fab.",
    "I hold harmless and covenant not to sue Example Fab for anything arising out of this application.",
    "Neither party may bring a class action or have a jury trial.",
    "This Agreement requires you and the Company to arbitrate disputes on an individual basis and not in court.",
    "Final and binding arbitration is the sole means of resolving covered claims between me and the Company.",
    "I have received, read and understood the Company's Mutual Arbitration Agreement, a copy of which was given to me "
    "with this application.",
    "By signing below I hereby release Example Fab from any and all claims and liability.",
])
def test_a_right_given_up_in_other_words_is_read(words):
    assert held(words, "Signature*", "Date*") == "01"
    assert held(words, "Full Name*", "Email*") == "0"


def test_a_posting_over_a_contact_form_signs_nothing():
    posting = "You must sign our Mutual Arbitration Agreement before your first day.\nYou will bring claims for our " \
              "members to arbitration.\nAs a condition of employment you are required to sign an arbitration agreement."
    assert held(f"{posting}\nApply for this job", "First Name*", "Last Name*", "Email*",
                headings=["Apply for this job"]) == ""


@pytest.mark.parametrize("words", [
    "I certify that working for Example Fab will not violate any non-compete or non-disclosure agreement.",
    "I agree to tell Example Fab about any non-compete agreement that binds me.",
    "I understand that I must disclose any restrictive covenants with a former employer.",
    "Nothing in this application waives your rights under the National Labor Relations Act.",
    "I understand that a conviction by a jury does not by itself bar me from employment.",
    "California applicants: you may ask for a copy of any report unless you waive that right by ticking the box.",
    "Example Fab's failure to act on a false statement shall not be a waiver of its rights.",
    "I certify that I am not bound by any non-compete agreement.",
    "You do not waive any rights under the Fair Credit Reporting Act by signing this.",
    "As a condition of employment, new employees must sign an arbitration agreement when they start.",
    "This position is covered by a union agreement whose grievance steps end in arbitration.",
    "Employees receive a tuition waiver after one year.",
    "Non-Compete Agreement\nAre you bound by a non-compete agreement?*",
])
def test_words_that_give_no_right_up_leave_the_signature_to_the_desk(words):
    assert held(f"{words}\n{TRUE}", "Signature*", "Date*") == held(f"{words}\n{TRUE}", "Full Name*", "Date*") == ""


@pytest.mark.parametrize("words", [
    # (what looks like one of those, and does give a right up)
    "Nothing in this agreement waives your statutory rights, but you waive your right to a jury trial.",
    "I agree to be bound by the Company's non-compete agreement and will not breach it.",
    "I will not breach any non-compete agreement with the Company.",
    "You agree that no delay will be a waiver, and you waive any class action.",
])
def test_a_right_given_up_beside_words_that_keep_one_is_read(words):
    assert held(f"{words}\n{TRUE}", "Signature*") == "0"


def test_a_sites_foot_past_its_own_button_signs_nothing():
    foot = "By using this site, you agree to our Terms of Use, which include binding arbitration of disputes."
    page = f"{TRUE}\nYour Name*\nBack Continue\nContinue\n{foot}"
    assert signs_away(page, boxes("Your Name*"), buttons=["Continue"]) == {}
    # (an agreement under the name, and before the button, is what it signs)
    assert list(signs_away(f"{TRUE}\nYour Name*\n{SAYS}\nContinue\n{foot}", boxes("Your Name*"),
                           buttons=["Continue"])) == ["0"]


def test_a_jobs_title_that_names_arbitration_is_no_agreement():
    for title in ("Arbitration Program Specialist", "Labor Relations and Arbitration Program Manager"):
        assert held(f"{title}\n{TRUE}", "First Name*", "Last Name*", headings=[title]) == ""
        assert held(f"{title}\n{TRUE}", "Full Name*", "Date*", headings=[title]) == ""


def test_a_long_forms_own_name_is_not_what_signs_the_statement_at_its_foot():
    """Edwards Vacuum's one long page (live): its names at the top, its release at the foot, sent by its Submit."""
    labels = ["First name", "Last name", "Email address", "City"]
    text = "\n".join(["Profile Information", *labels, "I hereby release Example Fab from any liability."])
    assert signs_away(text, boxes(*labels)) == {}
    # (its required ones start with a star and a hard space, and the form reader lists a box from further down first)
    drawn = "\n".join(["Profile Information", *(f"*\xa0{x}" for x in labels), "Language",
                       "I hereby release Example Fab from any liability."])
    assert signs_away(drawn, boxes("Language", *(f"* {x}" for x in labels))) == {}
    folded = "Your name and work history are checked.\nI hereby release Example Fab from any liability."
    assert signs_away("\n".join(labels), boxes(*labels), apart=[folded]) == {}


GIVES = "I certify that my answers are true. I agree that any dispute with Example Fab will be settled by final and " \
        "binding arbitration, and I give up my right to a jury trial."


@pytest.mark.parametrize("others", ["References", "Emergency Contact"])
@pytest.mark.parametrize("label", ["Full Name*", "Your Name*", "Name*", "Signature*"])
def test_a_statement_after_other_peoples_part_is_the_persons_whatever_stands_over_it(others, label):
    """The last look at 0.4.89: under an h4, a bold line or no heading, which the form reader gives as none, the
    applicant's own signature was taken for a reference's."""
    labels = ["Name*", "Phone*", label, "Date*"]
    for title in ("", "Applicant's Statement\n"):
        text = f"{others}\nName*\nPhone*\n{title}{GIVES}\n{label}\nDate*"
        assert sorted(signs_away(text, boxes(*labels), headings=[others])) == ["2", "3"]
        within = [{**b, "section": others} for b in boxes(*labels)]  # (a fieldset's legend)
        assert sorted(signs_away(text, within, headings=[others])) == ["2", "3"]
        plain = text.replace(GIVES, TRUE)
        for form in (within, boxes(*labels)):
            assert signs_away(plain, form, headings=[others]) == {}


@pytest.mark.parametrize("others", ["References", "Emergency Contact", "Current Supervisor", "Parent or Guardian 2",
                                    "Another person: Doctor"])
@pytest.mark.parametrize("label", ["Full Name*", "Full Legal Name*", "Name*"])
def test_a_line_about_arbitration_after_other_peoples_part_holds_the_name_under_it(others, label):
    """The form reader ends another person's part only where the page says so: a name after it, under a line that binds
    nobody in so many words, may be the applicant's to sign with, whatever part the reader gives it."""
    part, labels = others.removeprefix("Another person: "), ["Name*", "Phone*", label, "Date*"]
    form = [{**b, "section": s} for b, s in zip(boxes(*labels), (others, others, others, ""))]
    for says, theirs in (("Arbitration applies to all disputes with Example Fab.", ["2", "3"]), (TRUE, [])):
        text = f"{part}\nName*\nPhone*\n{says}\n{label}\nDate*"
        assert sorted(signs_away(text, form, headings=[part])) == theirs


@pytest.mark.parametrize("title", ["Employee Relations Specialist", "Family and Parent Liaison Coordinator"])
def test_a_jobs_title_with_a_persons_word_in_it_frees_no_name(title):
    text = f"Mutual Arbitration\n{SAYS}\n{title}\nFull Name*\nDate*"
    for section in ("", title):
        form = [{**b, "section": section} for b in boxes("Full Name*", "Date*")]
        assert sorted(signs_away(text, form, headings=[title])) == ["0", "1"], section


@pytest.mark.parametrize("others", ["Parent or Guardian", "Spouse", "Another person: Doctor",
                                    "Another person: Who referred you?"])
def test_another_persons_whole_name_is_no_signature(others):
    """Their part named by the reader's newer words: a page that speaks of arbitration doesn't have them sign it."""
    part = others.removeprefix("Another person: ")
    form = [{**b, "section": others} for b in boxes("Full Legal Name*", "Relationship")]
    text = f"Arbitration applies to all disputes with Example Fab.\n{part}\nFull Legal Name*\nRelationship"
    assert signs_away(text, form) == {}


def test_a_check_of_references_by_its_title_is_signed_by_the_applicant():
    title = "Reference Check Authorization"
    says = "I authorize the persons named to give Example Fab any information and release all parties from liability."
    assert held(f"{title}\n{says}", "Full Name*", "Date*", headings=[title]) == "01"


@pytest.mark.parametrize("label", ["Signature*", "Full Name*"])
@pytest.mark.parametrize("words", [
    "I release the Company, its parents, subsidiaries, officers, employees and agents, my former employers, schools, "
    "law enforcement agencies and references from liability for giving or using this information.",
    "I agree that neither Example Fab nor any person who gives information about me will be liable to me for doing so.",
    "I absolve Example Fab and all persons who give it information about me of any liability.",
    "Any claim I have will be decided by JAMS under its employment rules and not by a court.",
    "I certify that my answers are true and I relinquish my right to a trial in court.",
    "My signature shows that I have knowingly and voluntarily given up rights to sue in court.",
    "I accept the Mutual Dispute Agreement.",
    "I agree to pay the Company back for my training if I leave within a year.",
    "I grant the Company the right to use my photo.",
    "For one year after I leave I agree not to work for any competitor of the Company within 50 miles.",
    "I assign to the Company all inventions I make.",
    "I will not hire away the Company's staff for one year.",
    "I release my former employers and anyone they name for what they say in a reference check.",
    "I agree to complete two years of service.",
    "I agree not to tell anyone what I learn here.",
    "I understand and agree that:\nThe Company may take what I owe it out of my last pay.",
])
def test_only_what_an_applications_own_statement_says_is_signed_for_them(words, label):
    """The rule turned round: no list of wordings, but a sentence that binds the person to anything else is theirs."""
    assert held(f"{TRUE}\n{words}", label, "Date*") == "01"


@pytest.mark.parametrize("words", [
    # (Amkor's, Arizona Public Service's, EMD's, Insight's and Pfeiffer's, saved, their names changed)
    "I certify that I have read and understand the applicant instructions on page one of this application and that the "
    "answers given by me are complete and accurate.",
    "I understand that if any false information is given, or any material fact suppressed, I will not be employed, or, "
    "if I am already employed when the information becomes known, my employment may be terminated.",
    "I understand that Example Fab may share the information contained in this application for employment with its "
    "employees and contractors for business reasons and I hereby consent to such sharing.",
    "By my signature below, I acknowledge that my offer is contingent upon receiving successful medical clearance for "
    "all essential functions of the role.",
    "By typing in the boxes below and clicking Apply, I hereby confirm the authorizations and consents provided by me, "
    "and confirm my agreement to the use of an electronic method of signature.",
    "I authorize investigation of all statements contained in this application for employment as may be necessary.",
    "I authorize the Company to secure a motor vehicle record if my job requires any driving.",
    "I agree to submit proof of my legal status to work in the United States.",
    "I hereby understand and acknowledge that any employment relationship with this organization is of an at will "
    "nature.",
    "I further understand and agree that my information will be used as described in our Privacy Policy.",
    # (and the usual others)
    "I authorize the persons, schools, current employer and other organizations named in this application to provide "
    "Example Fab with any relevant information that may be required to arrive at an employment decision.",
    "I understand that the Company may contact my references and past employers and I authorize them to answer.",
    "You agree that your electronic signature is the legal equivalent of your manual signature on this application.",
    "I have read the above statements and agree to them.",
    "I agree to take a drug test and to the release of the results to Example Fab.",
    "I agree, if hired, to comply with the rules and policies of the Company.",
    "I acknowledge that this application is not a contract of employment nor a promise of one.",
    "I acknowledge that Example Fab is an equal opportunity employer.",
    # (what stands on such pages beside it: Matheson's, Marriott's, Edwards Vacuum's, TEKsystems' and Wells Fargo's)
    "I hereby authorize my former employers, schools, and any other individual or organization to provide such "
    "information.",
    "I ACKNOWLEDGE AND CONFIRM THAT I HAVE READ, UNDERSTAND AND AGREE TO ALL OF THE FOREGOING.",
    "No promises regarding continued employment have been made to me, and I understand that no such promises or "
    "guarantees are binding unless made in writing.",
    "By applying, you acknowledge and agree that your application may be reviewed using AI tools.",
    "By clicking Accept All Cookies, you agree to the storing of cookies on your device to enhance site navigation.",
    "If you receive and accept an offer of employment in connection with your application, Example Fab will process "
    "your data to establish the employment relationship.",
])
def test_an_applications_own_statement_is_still_signed(words):
    for label in ("Signature*", "Full Name*", "Initials*"):
        assert held(f"{words}\n{TRUE}", label, "Date*") == "", signs_away(words, boxes(label))


@pytest.mark.parametrize("words", [
    "You authorize refunds, waive late fees and resolve customer claims.",
    "You understand customer needs, waive fees when it helps, and settle claims.",
    "If offered a position, you must agree to our Mutual Arbitration Agreement as a condition of employment.",
    "By accepting an offer of employment, you agree to arbitrate all disputes with Example Fab.",
    "Applicants must agree to arbitration as a condition of employment.",
    "Arbitration Agreement\nNew hires sign our arbitration agreement on their first day.",
])
@pytest.mark.parametrize("labels", [["First Name*", "Last Name*", "Email*", "Phone*"],
                                    ["Full Name*", "Email*", "Phone*"]],
                         ids=["first and last", "full"])
def test_a_postings_words_above_the_applications_heading_sign_nothing(words, labels):
    """An ordinary one-page application: the posting, "Apply for this job", and the person's details."""
    heads = ["Arbitration Agreement"] if words.startswith("Arb") else []
    apply = "Apply for this job"
    assert held(f"{apply}\n{words}\n{apply}", *labels, headings=[*heads, apply]) == ""
    # (what's under that heading still counts)
    assert held(f"{apply}\n{SAYS} {JURY}", *labels, headings=[apply])[:1] == "0"


@pytest.mark.parametrize("tick", [
    "I do not agree to the Mutual Arbitration Agreement", "I decline to be bound by the arbitration agreement",
    "Check this box if you do not agree", "I do not consent to arbitration", "I do not want to be bound by arbitration",
    "No, I do not agree", "I agree to be contacted about this application by email",
    "I agree to a background check", "I agree to the arbitration agreement", "I agree",
])
def test_a_tick_that_may_stay_empty_takes_no_agreement(tick):
    """Going on past it is what binds the person: a way out left empty, another thing agreed to, or an optional yes."""
    box = {"id": "t", "kind": "checkbox", "label": tick, "value": False}
    page = f"{SAYS}\nIf you do not want to be bound, tick the box below before you continue.\n{tick}"
    assert going_on_agrees(page, [box], "Continue") == SAYS
    asked = {**box, "required": True}
    takes = tick in ("I agree", "I agree to the arbitration agreement")
    assert (going_on_agrees(page, [asked], "Continue") == "") == takes
    assert (going_on_agrees(page, [{**box, "value": True}], "Continue") == "") == takes  # (or the person ticked it)


def test_a_references_name_signs_nothing():
    form = [*boxes("Name*"), {"id": "r", "label": "Relationship*", "kind": "text", "value": ""}]
    assert signs_away(f"{BELOW}References\nName*\nRelationship*", form, headings=["References"]) == {}


@pytest.mark.parametrize("words", [
    "By clicking Continue you accept this agreement.",
    "By clicking Continue, you acknowledge that you have read and accept the terms of this agreement.",
    "Continuing constitutes acceptance of this agreement.",
    "Going on to the next page means that you accept this agreement.",
    "Select Continue to accept these terms.",
    "By clicking the button below you agree to be bound by it.",
    "By moving to the next page you consent to it.",
    "By clicking Continue you sign this agreement electronically.",
])
def test_a_press_that_takes_the_agreement_the_page_holds_is_told(words):
    assert going_on_agrees(f"{SAYS}\n{words}", [], "Continue") == words
    assert going_on_agrees(f"{TITLE}\n{words}", [], "Continue", [TITLE]) == words
    # (nothing given up there; one that only names a site's terms; or the words are another button's)
    assert not going_on_agrees(f"Our Privacy Policy\n{words}", [], "Continue", ["Privacy"])
    assert not going_on_agrees(f"Our Terms of Use hold an arbitration clause.\n{words}", [], "Continue")
    if "Continue " in words and "clicking" in words:
        assert going_on_agrees(f"{SAYS}\n{words}", [], "Next") == SAYS  # (the agreement there, by itself)


@pytest.mark.parametrize("words", [
    "By continuing with your application, you agree to the terms of this agreement.",
    "Your continued participation in the application process constitutes your acceptance of this agreement.",
    "By moving forward in the application process, you accept this agreement.",
    "By completing this step you agree to the terms above.",
    "By advancing to the next page, you accept this agreement.",
    "If you do not agree to these terms, do not continue.",
    "Clicking Continue serves as your electronic signature.",
    "You must read and accept this agreement to go on with your application.",
    "By clicking Continue, you agree to submit all disputes to this process.",
    "",
])
def test_going_on_from_a_page_that_holds_an_agreement_is_the_persons(words):
    """However the page says that going on takes it, or says nothing of it (the review of 23d09b1)."""
    assert going_on_agrees(f"{SAYS}\n{words}", [], "Continue")
    assert going_on_agrees(f"{TITLE}\n{words}", [], "Continue", [TITLE])
    # (a box there that takes it, not answered yet, is what the person is asked; one with another answer isn't)
    tick = {"id": "t", "kind": "checkbox", "label": "I accept the agreement", "value": False, "required": True}
    if not words:
        assert not going_on_agrees(f"{SAYS}\nI accept the agreement", [tick], "Continue")
        assert not going_on_agrees(f"{SAYS}\nI accept the agreement Continue", [tick], "Continue")


@pytest.mark.parametrize("words, button, held", [
    ("By clicking Start application you agree to binding arbitration of any dispute.", "Start application", True),
    ("By starting an application you agree to binding arbitration of any dispute.", "Start application", True),
    ("By clicking Apply Now you agree to our Mutual Arbitration Agreement.", "Apply Now", True),
    # (what stands on a posting beside its Apply, and the site's terms: Henderson's NEOGOV and Randstad's, saved)
    (SAYS, "Apply", False),
    ("By using our services, you acknowledge and agree that any dispute goes to binding arbitration.", "Continue",
     False),
])
def test_a_postings_own_way_in_that_agrees_is_told(words, button, held):
    assert bool(going_on_agrees(words, [], button)) == held


def test_a_choice_of_the_sites_banner_is_not_going_on():
    """Texas Roadhouse's cookie banner (live)."""
    banner = "Subject to your selection to the right, you agree to the use of these technologies and our Terms of " \
             "Use (which contains important waivers)."
    assert not going_on_agrees(banner, [], "Upload Resume")
    # (nor a site's terms of what using it later means: NEOGOV's, live)
    terms = "Your continued use of the Services after we post revised terms means that you accept the changes."
    assert going_on_agrees(f"{SAYS}\n{terms}", [], "Next") == SAYS
    assert not going_on_agrees(terms, [], "Next")
    waiver = "No waiver of these terms shall be deemed a further or continuing waiver of them."
    assert going_on_agrees(f"{SAYS}\n{waiver}", [], "Next") == SAYS
    assert not going_on_agrees(waiver, [], "Next")
    # (nor its privacy policy, over terms of use with a part called "waiver": Randstad's, live)
    policy = "By clicking the 'Continue' options below, you are agreeing to our privacy policy below."
    assert not going_on_agrees(f"{policy}\nwaiver\nThe laws of Georgia apply.", [], "Continue")
    assert going_on_agrees(f"{policy}\n{SAYS}", [], "Continue")
    assert going_on_agrees("By clicking Continue you accept our privacy policy and the agreement above.\n"
                           "Mutual Arbitration Agreement", [], "Continue")


@pytest.mark.parametrize("words, button, held", [
    ("By continuing below you waive your right to a jury trial.", "Next", True),
    ("By clicking Continue you agree to binding arbitration of all disputes.", "Continue", True),
    ("If you continue, you agree to the following:\nAny dispute shall be resolved by binding arbitration.", "Next",
     True),
    ("By clicking Continue you agree to binding arbitration of all disputes.", "Next", False),  # (another button's)
    ("By submitting this application you agree to arbitration.", "Next", False),  # (the review page's look says it)
    # (nothing says what going on means: a page that holds one, with no box there to take it)
    (SAYS, "Continue", True),
    ("By continuing, you agree to our Terms of Use.", "Continue", False),
    ("By continuing you acknowledge that employment is at will.", "Continue", False),
])
def test_going_on_that_gives_up_a_right_is_told_from_other_words(words, button, held):
    assert bool(going_on_agrees(words, [], button)) == held


# ------------------------------------------------------------------ the desk, on made-up pages
def page(form: str, title: str = TITLE) -> str:
    return f"""<!doctype html><html><head><title>{title}</title></head><body><main><h2>{title}</h2>{form}
<button type=button onclick="const all=[...document.querySelectorAll('input')];
 if(all.some(i=>i.required&&!i.value))return;
 fetch('/signed?'+all.map(i=>i.value).join('&'),{{method:'POST'}}).then(()=>location='/review')">Continue</button>
</main>{FOOT if FOOTED else ""}</body></html>"""


FOOT = "<footer><p>By using this site, you agree to our Terms of Use, which include binding arbitration of " \
       "disputes.</p></footer>"
FOOTED = False  # (set by the test of a site's foot)
CASES = {
    "text, your name": TEXT + name_box("Your Name*"),
    "text, signature": TEXT + name_box("Electronic Signature*"),
    "title only, your name": "<p>Please read the attached agreement and type your name to go on.</p>"
                             '<a href="/a.pdf">Agreement</a>' + name_box("Your Name*"),
    "text, full name and date": TEXT + name_box("Full Legal Name*") + name_box("Date*"),
    "text, no box": TEXT.replace("signing below", "continuing"),
}


# Made-up pages with no heading of the agreement's own: (the form, its button, what the page's words say of it)
PRESSED = {
    "accepts this agreement": f"<p>{SAYS}</p><p>By clicking Continue you accept this agreement.</p>",
    "going on accepts": f"<p>{SAYS}</p><p>Going on to the next page means that you accept this agreement.</p>",
}
UNTITLED = {
    "first and last name": TEXT + name_box("First Name*") + name_box("Last Name*") + name_box("Date*"),
    "a contact detail beside it": TEXT + name_box("Full Name*") + name_box("Email*") + name_box("Date*"),
    "a printed name first": TEXT + name_box("Print Name*") + name_box("Signature*") + name_box("Date*"),
    "only linked": '<p>Read the <a href="/a.pdf">Arbitration Agreement</a>, then type your name.</p>'
                   + name_box("Your Name*"),
    "folded shut": f"<details><summary>Agreement</summary>{TEXT}</details>" + name_box("Your Name*"),
    "drawn as the name is typed": '<div id=late></div>' + name_box("Your Name*") + "<script>your.oninput = () => { "
                                  f"late.innerHTML = {TEXT!r} }}</script>",
}


def go_through(srv, monkeypatch, form: str, title: str = TITLE, then=None, submit=False, review=""):
    """A job whose one step holds `form`, driven to a stop: the Run, and what was posted as it went on. `then(applier,
    r, signed)`: what the person does at the first stop. `submit`: the step's button sends the application, with
    "Submit for me" on. `review`: that is the page after it, which holds this too."""
    signed: list[str] = []

    class Site(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            signed.append(self.path)
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
            if self.path == "/job/1":
                body = "<h1>Technician</h1><p>" + "words " * 80 + '</p><a href="/apply"><button>Apply now</button></a>'
            elif self.path == "/apply":
                body = page(form, title).replace(
                    ">Continue<", ">Submit application<" if submit and not review else ">Continue<")
            else:
                body = page("<h3>Review</h3><p>First name: Alex</p>" + review, "Review").replace(
                    ">Continue<", ">Submit application<")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    url = f"http://127.0.0.1:{site.server_port}/job/1"
    job = srv.add_job(url=url, title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = submit

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=submit)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            if then is not None:
                await then(applier, r, signed)
            shown = {f["label"]: f.get("value") for f in (await srv.browser.read_again())["fields"]}
            return r, shown
        finally:
            await applier.stop()

    try:
        r, shown = run(go())
    finally:
        site.shutdown()
    return r, shown, signed


@pytest.mark.parametrize("case", CASES)
def test_the_desk_never_signs_away_a_right(srv, monkeypatch, case):
    r, shown, signed = go_through(srv, monkeypatch, CASES[case])
    assert (r.status, r.need, r.code, signed) == ("needs_you", "stuck", "agreement_theirs", []), (r.reason, r.log)
    assert not any(shown.values()) and not r.questions, shown
    assert "then press Carry on." in r.reason, r.reason
    assert json.loads(json.dumps(r.public()))["code"] == "agreement_theirs"  # (as the desk's page is sent it)
    assert ("decided by an arbitrator instead of a court" if shown else "gives up a legal right of yours") in r.reason
    assert ("sign it in the desk's browser window" if shown else "“Continue” is yours to press") in r.reason, r.reason
    assert TITLE in r.reason if shown else "waive your right to a jury trial" in r.reason, r.reason


@pytest.mark.parametrize("case", UNTITLED)
def test_nor_where_no_heading_names_the_agreement(srv, monkeypatch, case):
    r, shown, signed = go_through(srv, monkeypatch, UNTITLED[case], "Step 6 of 6")
    assert (r.status, r.code, signed) == ("needs_you", "agreement_theirs", []), (r.reason, r.log)
    left = {label: v for label, v in shown.items() if v and "Email" not in label}
    assert not left or case.startswith("drawn"), shown


@pytest.mark.parametrize("case", PRESSED)
def test_nor_presses_what_takes_the_agreement(srv, monkeypatch, case):
    r, _, signed = go_through(srv, monkeypatch, PRESSED[case], "Step 6 of 6")
    assert (r.status, r.code, signed) == ("needs_you", "agreement_theirs", []), (r.reason, r.log)
    assert "“Continue” is yours to press" in r.reason, r.reason


ITSELF = {  # (a consent the site chose itself: gone on with, it's agreed to)
    "ticked": f"<p>{SAYS}</p><label><input type=checkbox checked> I accept the agreement</label>",
    "chosen": f"<p>{SAYS}</p><fieldset><legend>Do you accept?*</legend><label><input type=radio name=a checked> "
              "I accept</label><label><input type=radio name=a> I do not accept</label></fieldset>",
}


@pytest.mark.parametrize("case", ITSELF)
def test_a_consent_the_site_gave_itself_is_never_gone_on_with(srv, monkeypatch, case):
    """And carried on after the card said so, it's the person's."""
    first = []

    async def carry_on(applier, r, signed):
        first.append((r.status, r.code, list(signed), r.reason))
        applier.resume(r.job_id)
        await asyncio.sleep(0.5)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))

    r, _, signed = go_through(srv, monkeypatch, ITSELF[case], "Step 6 of 6", carry_on)
    assert first[0][:3] == ("needs_you", "agreement_theirs", []), first
    assert "the site itself has already chosen" in first[0][3]
    assert r.status == "ready" and len(signed) == 1, (r.reason, r.log)


def test_an_agreement_in_a_box_named_a_foot_is_no_sites_foot(srv, monkeypatch):
    """The review of 23d09b1: class "card-footer", over the page's own Continue."""
    form = f'</main><div class="card-footer">{TEXT}</div>' + name_box("Your Name*")
    r, shown, signed = go_through(srv, monkeypatch, form, "Step 6 of 6")
    assert (r.status, r.code, signed) == ("needs_you", "agreement_theirs", []) and not any(shown.values()), r.reason


def test_the_card_says_which_boxes_are_still_empty_once_carried_on(srv, monkeypatch):
    async def half(applier, r, signed):
        await r.page.locator("input").first.fill("12/26/2026")
        applier.resume(r.job_id)
        await asyncio.sleep(0.5)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))

    r, _, signed = go_through(srv, monkeypatch, TEXT + name_box("Today's Date*") + name_box("Your Name*"),
                              "Step 6 of 6", half)
    assert (r.code, signed) == ("agreement_theirs", []) and "Still empty there: “Your Name" in r.reason, r.reason


SHADOW = ("<div id=host></div><script>host.attachShadow({{mode: 'open'}}).innerHTML = "
          "'<label for=n>{0}</label><input id=n>'</script>")
UNFILLED = {  # (a signature's line that is no box the desk can fill)
    "a read-only box": TEXT + "<label for=sig>Signature</label><input id=sig readonly>",
    "editable text": TEXT + "<div id=l>Signature*</div><div contenteditable=true aria-labelledby=l>&nbsp;</div>",
    "editable text, named before it": TEXT + "<div>Your Name*</div><div><p contenteditable>&nbsp;</p></div>",
    "a box in a web component": TEXT + SHADOW.format("Your Name*"),
    "a line drawn in words": TEXT + "<p>Applicant signature: ______________ Date: ________</p>",
    "a pad to draw it on": TEXT + "<p>Sign here</p><canvas width=300 height=80></canvas>",
}


@pytest.mark.parametrize("case", UNFILLED)
def test_a_step_with_a_signature_the_desk_cant_fill_is_the_persons_to_press(srv, monkeypatch, case):
    r, _, signed = go_through(srv, monkeypatch, name_box("City*") + UNFILLED[case], "Step 6 of 6")
    assert (r.status, r.code, signed) == ("needs_you", "agreement_theirs", []), (r.reason, r.log)
    if case != "a read-only box":
        assert "“Continue” is yours to press" in r.reason and "sign" in r.reason, r.reason


def test_a_read_only_signature_left_empty_is_never_gone_past(srv, monkeypatch):
    async def carry_on(applier, r, signed):
        applier.resume(r.job_id)
        await asyncio.sleep(0.5)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))

    form = name_box("City*") + UNFILLED["a read-only box"]
    r, _, signed = go_through(srv, monkeypatch, form, "Step 6 of 6", carry_on)
    assert (r.code, signed) == ("agreement_theirs", []) and "“Continue” is yours to press" in r.reason, r.reason


@pytest.mark.parametrize("says, sent", [(TEXT.replace(JURY, ""), 0), (f"<p>{TRUE}</p>", 1)])
@pytest.mark.parametrize("case", ["editable text", "a pad to draw it on", "a line drawn in words"])
def test_submit_for_me_leaves_a_page_with_such_a_line_to_the_person(srv, monkeypatch, case, says, sent):
    form = name_box("Full Name*") + name_box("Email*") + UNFILLED[case].replace(TEXT, says)
    r, _, signed = go_through(srv, monkeypatch, form, "Apply", submit=True)
    assert len(signed) == sent, (r.status, r.reason, r.look_at, r.log)
    assert sent or r.status == "ready" and "arbitration" in " ".join(r.look_at), (r.reason, r.look_at)


@pytest.mark.parametrize("case", UNFILLED)
def test_an_ordinary_line_the_desk_cant_fill_holds_nothing(srv, monkeypatch, case):
    form = name_box("City*") + UNFILLED[case].replace(TEXT, f"<p>{TRUE}</p>")
    r, _, signed = go_through(srv, monkeypatch, form, "Step 6 of 6")
    assert r.status == "ready" and len(signed) == 1, (r.reason, r.log)


@pytest.mark.parametrize("words, quoted", [
    (f"<p>{SAYS}</p><p>Clicking the button below means you agree to the terms above.</p>",
     "Clicking the button below means you agree to the terms above."),
    (f"<p>By clicking the button below, you agree to the following:</p><p>{SAYS}</p>",
     "By clicking the button below, you agree to the following:"),
    (f"<p>Clicking Next agrees to it.</p><p>By continuing, {SAYS[0].lower()}{SAYS[1:]}</p>",
     f"By continuing, {SAYS[0].lower()}{SAYS[1:]}"),
])
def test_the_card_quotes_what_the_page_says_of_the_press(srv, monkeypatch, words, quoted):
    r, _, signed = go_through(srv, monkeypatch, words, "Step 6 of 6")
    assert (r.code, signed) == ("agreement_theirs", []), (r.reason, r.log)
    assert f"in your name: “{quoted}”" in r.reason, r.reason
    assert "decided by an arbitrator instead of a court" in r.reason, r.reason


def test_an_agreement_drawn_since_the_page_was_looked_over_is_not_gone_on_with(srv, monkeypatch):
    read_again = srv.browser.read_again

    async def drawn(*a, **k):
        tab = await srv.browser.page()
        await tab.evaluate("(text) => { const at = document.getElementById('late'); if (at && your.value) "
                           "at.innerHTML = text; }", TEXT)
        return await read_again(*a, **k)

    monkeypatch.setattr(srv.browser, "read_again", drawn)
    r, shown, signed = go_through(srv, monkeypatch, "<div id=late></div>" + name_box("Your Name*"), "Step 6 of 6")
    assert (r.code, signed, any(shown.values())) == ("agreement_theirs", [], False), (r.reason, r.log)


@pytest.mark.parametrize("by", ["the desk", "the person since"])
def test_a_name_typed_before_the_agreement_was_drawn_is_taken_back(srv, monkeypatch, by):
    """The desk's own name and date are taken out from under it; what the person typed over them stays."""
    then = "your.value = 'By my own hand';" if by == "the person since" else ""
    form = "<div id=late></div>" + name_box("Your Name*") + name_box("Date*") + \
        f"<script>your.onblur = () => {{ late.innerHTML = {TEXT!r}; {then} }}</script>"
    r, shown, signed = go_through(srv, monkeypatch, form, "Step 6 of 6")
    assert (r.code, signed) == ("agreement_theirs", []), (r.reason, r.log)
    assert (shown["Date*"], shown["Your Name*"]) == ("", "" if by == "the desk" else "By my own hand"), shown
    if by == "the desk":
        assert "already" not in r.reason and any("took out what I had typed" in str(e) for e in r.log), r.reason
        assert not any("Name" in a["label"] for a in (r.public().get("went_in") or {}).get("answers", []))
    else:
        assert "Filled in there already: “Your Name" in r.reason, r.reason


@pytest.mark.parametrize("submit", [False, True], ids=["a step", "Submit for me"])
def test_a_statement_after_the_references_is_never_signed_nor_gone_past(srv, monkeypatch, submit):
    form = "<h3>References</h3>" + name_box("Name").replace(" required", "") + "<h4>Applicant's Statement</h4>" \
        f"<p>{GIVES}</p>" + name_box("Full Name*") + name_box("Date*") \
        + "<label><input type=checkbox> I agree to a background check</label>"
    r, shown, signed = go_through(srv, monkeypatch, form, "Step 6 of 6", submit=submit)
    assert (r.code, signed) == ("agreement_theirs", []), (r.reason, r.log)
    assert shown["Full Name*"] == shown["Date*"] == "", shown


@pytest.mark.parametrize("says", ["You authorize refunds, waive late fees and resolve customer claims.",
                                  "If offered a position, you must agree to our Mutual Arbitration Agreement."])
def test_an_application_under_its_posting_is_filled_and_sent(srv, monkeypatch, says):
    form = f"<p>{says}</p><h2>Apply for this job</h2>" + name_box("First Name*") + name_box("Last Name*") \
        + name_box("Email*") + name_box("Phone*")
    r, _, signed = go_through(srv, monkeypatch, form, "Cashier", submit=True)
    assert len(signed) == 1 and all(signed[0].partition("?")[2].split("&")), (signed, r.reason, r.log)


RELEASE = "I hereby release Example Fab, my former employers and all others from any and all liability for giving or " \
          "using information about me."


@pytest.mark.parametrize("says", [
    f"<h3>Applicant Statement</h3><p>{TRUE}</p><p>I agree that any dispute arising out of my application will be "
    "decided by final and binding arbitration.</p>",
    f"<h3>Mutual Arbitration Agreement</h3><p>{SAYS}</p>", f"<h3>Authorization</h3><p>{RELEASE}</p>"],
    ids=["a statement", "an agreement", "a release"])
@pytest.mark.parametrize("where", ["under", "over"])
def test_submit_for_me_never_sends_past_an_agreement_with_no_box(srv, monkeypatch, says, where):
    """On the page that sends the application, under the person's details or over their heading: it waits for their own
    Submit, which goes, and the card quotes the agreement."""
    theirs = "".join(map(name_box, ("First Name*", "Last Name*", "Email*", "Phone*")))
    form = theirs + says if where == "under" else f"{says}<h2>Contact Information</h2>{theirs}"

    async def submits(applier, r, signed):
        assert (r.status, signed) == ("ready", []), (r.status, r.reason, r.log)
        assert "holds an agreement that gives up a right" in " ".join(r.look_at), r.look_at
        applier.submit_now(r.job_id)
        await until(lambda: signed, about=state(r))

    go_through(srv, monkeypatch, form, "Apply", submits, submit=True)


THEIR_DETAILS = "".join(map(name_box, ("First Name*", "Last Name*", "Email*", "Phone*")))
# (two of the application's own questions, as Capital One's Workday asks them and its review page repeats them)
QUESTIONS = [
    "Are you subject to any restriction by a current or former employer? (Such restrictions can typically be found in "
    "offer letters, non-compete or non-solicitation agreements, equity and incentive agreements, and/or company "
    "handbooks)*",
    "To proceed with your application, please acknowledge receipt and confirm your understanding of your obligation to "
    "disclose directly to and receive pre-approval from the Ethics Office if you join Example Fab.*"]
ASKED = "".join(f'<label for="q{n}">{q}</label><select id="q{n}" required><option></option><option>Yes</option>'
                "<option>No</option></select>" for n, q in enumerate(QUESTIONS))
DUTIES = "I release tools to production after maintenance."
THEIR_TICK = f"<p>{SAYS}</p><label><input type=checkbox id=t required> I agree to the Mutual Arbitration " \
             "Agreement</label>"
REPEATED = {
    "its questions": (ASKED, f"<p>{QUESTIONS[0]}</p><p>No</p><p>{QUESTIONS[1]}</p><p>Yes</p>"
                    "<p>Yes, I have read and consent to the terms and conditions</p>"),
    "their past work": ("", f"<h3>Work experience</h3><p>{DUTIES}</p>"),
}
AGAIN = {  # an agreement the person took on the step, as the last page shows it
    "their own yes": "<h3>Agreement</h3><p>I agree to the Mutual Arbitration Agreement: Yes</p>",
    "its words": f"<h3>Agreement</h3><p>{SAYS}</p><p>I agree to the Mutual Arbitration Agreement</p><p>Yes</p>",
}


async def they_answer(applier, r, signed):
    """The person answers what the desk stopped to ask, on its card, and carries on."""
    for _ in range(3):
        if r.status != "needs_you" or not r.questions:
            return
        for q in r.questions:
            r.once[pipeline.question_key(q["label"])] = True if q.get("kind") == "checkbox" else \
                "No" if q["label"].startswith("Are you subject") else "Yes"
        applier.resume(r.job_id)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))


@pytest.mark.parametrize("case", list(REPEATED))
def test_a_review_page_that_only_repeats_the_application_is_sent(srv, monkeypatch, case):
    """The application's own questions, or the person's past work."""
    asks, repeats = REPEATED[case]
    prof = yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))
    prof["work_history"][0]["description"] = f"PMs on etch tools. {DUTIES}"
    config.profile_path().write_text(yaml.safe_dump(prof), encoding="utf-8")
    r, _, signed = go_through(srv, monkeypatch, THEIR_DETAILS + asks, "Your details", they_answer, submit=True,
                              review=repeats)
    assert len(signed) == 2, (signed, r.reason, r.look_at, r.log)  # (the step, and the Submit)


ADDED = {  # what the last page says, its headings, and what an earlier page said
    "taken by its name": ("Mutual Arbitration Agreement\nBy clicking Submit Application, I accept and agree to the "
                          "agreement above.", ["Mutual Arbitration Agreement"],
                          "Documents you will see: Mutual Arbitration Agreement (PDF). First name Last name"),
    "after their own I agree": ("I agree\nMutual Arbitration Agreement\nBy submitting I agree to be bound by it.",
                                ["Mutual Arbitration Agreement"],
                                "I agree\nMutual Arbitration Agreement will be shown later"),
    "words of a question": ("I release the company from all liability.", [],
                            "Would you say that I release the company from all liability. on the last page?"),
    "its start": ("I agree to binding arbitration", [],
                  "In my last job I agree to binding arbitration of any dispute was a clause I drafted"),
    "its name in a question": ("Arbitration Agreement\nBy submitting this application you agree to the terms above.",
                               ["Arbitration Agreement"], "Experience with arbitration agreements\nArbitration "
                               "Agreement drafting"),
    "after a colon": ("I have read and agree to the following: Arbitration Agreement", [], "Arbitration Agreement"),
    "before the employer": ("I agree to binding arbitration of all claims with: Example Fab", [], "Example Fab"),
    "a release before it": ("I release from all liability arising out of any check of my background: Example Fab", [],
                            "Example Fab"),
}


@pytest.mark.parametrize("case", list(ADDED))
def test_an_agreement_only_named_before_is_still_taken_by_sending(case):
    """An earlier page that spoke of it, or held some of its words, isn't one where the person took it."""
    words, headings, before = ADDED[case]
    assert sending_takes(words, [], "Submit Application", headings, asked=[before], work=["Example Fab"])


@pytest.mark.parametrize("case", list(AGAIN))
def test_an_agreement_shown_again_on_the_last_page_waits_for_their_submit(srv, monkeypatch, case):
    """Taken by the person on a step before: which agreement a tick there took can't be told for sure."""
    r, _, signed = go_through(srv, monkeypatch, THEIR_DETAILS + THEIR_TICK, "Your details", they_answer, submit=True,
                              review=AGAIN[case])
    assert r.status == "ready" and len(signed) == 1, (signed, r.reason, r.log)


def test_an_agreement_the_review_page_adds_is_still_the_persons(srv, monkeypatch):
    """Beside what it repeats: one that nobody has taken."""
    r, _, signed = go_through(srv, monkeypatch, THEIR_DETAILS + ASKED, "Your details", they_answer, submit=True,
                              review=REPEATED["its questions"][1] + f"<p>{SAYS}</p>")
    assert r.status == "ready" and len(signed) == 1, (signed, r.reason, r.log)
    assert "agreement that gives up a right" in " ".join(r.look_at), r.look_at


BAR = "<ol><li>Your details</li><li>Arbitration Agreement</li></ol><p>Example Fab</p>"
PDF = '<p><a href="/arb.pdf" target=_blank>View document</a></p>'
YES_NO = "<fieldset><legend>Do you agree to the Mutual Arbitration Agreement? *</legend>" + "".join(
    f"<label><input type=radio name=ag value={a} required> {a}</label>" for a in ("Yes", "No")) + "</fieldset>"
NAMELESS = "Example Fab uses final and binding arbitration to resolve employment disputes. Arbitration replaces a " \
           "trial by judge or jury."
TAKEN_ABOVE = "By continuing, I acknowledge and agree to the terms above."
NOT_TAKEN = {  # what the step holds, and what the last page does
    "its step in the bar": (BAR, f"{BAR}<h3>Arbitration Agreement</h3>{PDF}"),
    "in effect once sent": (BAR, f"{BAR}<h3>Arbitration Agreement</h3><p>This agreement takes effect when you submit "
                                 f"your application.</p>{PDF}"),
    "the following": (BAR, "<p>I have read and agree to the following: Arbitration Agreement</p>" + PDF),
    "No to it in the question": (YES_NO.replace("Do you agree to the Mutual Arbitration Agreement?",
                                                f"{SAYS} Do you agree?"),
                                 f"<p>{SAYS}</p><p>I accept the terms above.</p>"),
    "the taking asked before": (
        f"<label><input type=checkbox required> {TAKEN_ABOVE} *</label>",
        f"<p>{NAMELESS}</p><p>{TAKEN_ABOVE}</p>"),
    "its words asked before": (YES_NO.replace("Do you agree to the Mutual Arbitration Agreement?",
                                              f"{NAMELESS} Have you read about our program before?"),
                               f"<p>{NAMELESS}</p><p>By clicking the button below, I accept the terms above.</p>"),
    "all of it asked, their No": (YES_NO.replace("Do you agree to the Mutual Arbitration Agreement?",
                                                 f"{NAMELESS} {TAKEN_ABOVE} Do you agree?"),
                                  f"<p>{NAMELESS} {TAKEN_ABOVE} Do you agree?</p><p>No</p>"),
    "their No": (f"<p>{SAYS}</p>{YES_NO}", f"<p>{SAYS}</p><p>I accept the terms above.</p>"),
}


async def they_say_no(applier, r, signed):
    """As they_answer, with No to the agreement, on the card."""
    if r.status == "needs_you" and r.questions:
        for q in r.questions:
            r.once[pipeline.question_key(q["label"])] = True if q.get("kind") == "checkbox" else "No"
        applier.resume(r.job_id)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))


@pytest.mark.parametrize("case", list(NOT_TAKEN))
def test_an_agreement_a_step_before_named_or_they_refused_is_never_sent_past(srv, monkeypatch, case):
    """A progress bar that names the agreement's step, or the person's No to it, isn't their yes."""
    step, last = NOT_TAKEN[case]
    r, _, signed = go_through(srv, monkeypatch, THEIR_DETAILS + step, "Your details", they_say_no, submit=True,
                              review=last)
    assert r.status == "ready" and len(signed) == 1, (signed, r.reason, r.log)
    assert "agreement that gives up a right" in " ".join(r.look_at), r.look_at


@pytest.mark.parametrize("words, box, taken", [
    (RELEASE, None, True), (SAYS, None, True), (f"By clicking Submit you accept this.\n{SAYS}", None, True),
    (RELEASE, {"id": "t", "kind": "checkbox", "label": "I agree to the above", "required": True}, False),
    ("I authorize Example Fab to check my references and release them from liability to do so.", None, True),
    (TRUE, None, False), ("I understand that employment is at will.", None, False),
    ("I agree to work the hours listed.", None, False), ("Yes, I have read and consent to the terms", None, False),
    # (a posting's words over a one-page form; and the same agreement in the applicant's own words)
    ("You waive late fees and resolve customer claims.", None, False),
    ("If offered a position, you must agree to our Mutual Arbitration Agreement.", None, False),
    ("By accepting an offer of employment, you agree to arbitrate all disputes with Example Fab.", None, False),
    ("Applicants must agree to arbitration as a condition of employment.", None, False),
    ("If hired, I agree to arbitrate all disputes with Example Fab.", None, True),
    ("To apply, you must agree to binding arbitration of all disputes.", None, True),
    ("As a condition of employment, you agree that all disputes are decided by binding arbitration.", None, True),
])
@pytest.mark.parametrize("button", ["Submit application", "Apply"])
def test_what_sending_from_a_page_takes(words, box, taken, button):
    assert bool(sending_takes(words, [box] if box else [], button)) == taken


def test_an_agreement_a_typed_name_takes_is_read_over_the_contact_heading():
    """What says that typing the name agrees is of the name's boxes, wherever it stands; a posting's words aren't."""
    signs = "Before you apply\nBy typing your name below you agree to binding arbitration of all disputes."
    for heading in ("Contact Information", "Apply for this job", "Your application"):
        assert held(f"{signs}\n{heading}", "First Name*", "Last Name*", "Email*", "Phone*", headings=[heading])
    assert held(f"{signs}\nApplication Form", "Full Name*", "Email*", headings=["Application Form"])


def test_claudes_own_click_leaves_such_a_step_to_the_person(srv, monkeypatch):
    """As the desk's does (test_nor_presses_what_takes_the_agreement); a step that agrees to nothing is pressed."""
    async def click(form):
        tab = await srv.browser.page()
        await tab.set_content(page(form, "Step 2 of 6"))
        await tab.evaluate("() => { window.pressed = 0; document.querySelector('button').onclick = () => pressed++; }")
        button = next(a["id"] for a in (await srv.inspect_form())["actions"] if a["text"] == "Continue")
        said = [str(await srv.mcp.call_tool("click", {"target": t})) for t in (button, "Continue")]
        return said, await tab.evaluate("window.pressed")

    said, pressed = run(click(PRESSED["accepts this agreement"]))
    assert not pressed and all("theirs to press" in s and "arbitration" in s or "accept" in s for s in said), said
    assert run(click(f"<p>{TRUE}</p>"))[1] == 2


@pytest.mark.parametrize("words", ["Continue", "Add another"])
def test_claudes_click_finds_a_button_the_page_drew_again(srv, words):
    """By the words its id had (Oracle's pages replace their buttons as they draw again)."""
    async def go():
        tab = await srv.browser.page()
        await tab.set_content(f"<main><h2>Step 2</h2><label>City <input></label><div id=w><button type=button>{words}"
                              "</button></div></main>")
        button = next(a["id"] for a in (await srv.inspect_form())["actions"] if a["text"] == words)
        await tab.evaluate("""words => { window.pressed = 0; const b = document.createElement('button');
            b.type = 'button'; b.textContent = words; b.onclick = () => pressed++;
            document.getElementById('w').replaceChildren(b); }""", words)
        await srv.mcp.call_tool("click", {"target": button})
        return await tab.evaluate("window.pressed")

    assert run(go()) == 1


@pytest.mark.parametrize("by", ["its old id", "its words"])
@pytest.mark.parametrize("there, theirs", [
    ("Continue to the next step", True), ("Continue", True), ("Continue shopping", False)])
def test_claudes_click_that_lands_on_a_longer_named_step_is_held_too(srv, by, there, theirs):
    """The click finds a button that isn't there now by its words, as a part of another's: what it would press is what
    is looked at, on the page as it is. A button that is no step's is pressed as ever."""
    def step(button, words=""):
        return ("<title>x</title><script>window.hit = []</script><main><h2>Step</h2><button type=button>Back</button>"
                f"<button type=button onclick='hit.push(1)'>{button}</button>{words}</main>")
    agree = (f"<p>You and Example Fab agree that any dispute shall be resolved exclusively by final and binding "
             f"arbitration.</p><p>By clicking {there} you accept this agreement.</p>")

    async def go():
        tab = await srv.browser.page()
        await tab.route("http://x.test/**", lambda r: r.fulfill(status=200, content_type="text/html", body=(
            step(there, agree) if "/2" in r.request.url else step("Continue"))))
        await tab.goto("http://x.test/1")
        button = next(a["id"] for a in (await srv.inspect_form())["actions"] if a["text"] == "Continue")
        await tab.goto("http://x.test/2")
        said = str(await srv.mcp.call_tool("click", {"target": button if by == "its old id" else "Continue"}))
        return said, await tab.evaluate("hit.length")

    said, pressed = run(go())
    assert ("theirs to press" in said, pressed) == ((True, 0) if theirs else (False, 1)), said


def test_a_way_out_of_the_agreement_left_empty_is_never_gone_past(srv, monkeypatch):
    form = f"<p>{SAYS}</p><p>If you do not want to be bound, tick the box below before you continue.</p>" \
           "<label><input type=checkbox> I do not agree to the Mutual Arbitration Agreement</label>"
    r, _, signed = go_through(srv, monkeypatch, form, "Mutual Arbitration Agreement")
    assert (r.code, signed) == ("agreement_theirs", []) and "“Continue” is yours to press" in r.reason, r.reason


def test_a_statement_of_another_kind_is_said_for_what_it_is(srv, monkeypatch):
    says = "I agree to pay Example Fab back for my training if I leave within a year."
    form = f"<p>{TRUE} {says}</p>" + name_box("Signature*") + name_box("Date*")
    r, shown, signed = go_through(srv, monkeypatch, form, "Applicant statement")
    assert (r.code, signed, any(shown.values())) == ("agreement_theirs", [], False), (r.reason, shown)
    assert "may bind you to more than an application's usual statements do" in r.reason and says in r.reason, r.reason


def test_the_name_printed_by_the_person_leaves_the_signature_theirs(srv, monkeypatch):
    async def print_only(applier, r, signed):
        await r.page.fill("#print", "S R")
        applier.resume(r.job_id)
        await asyncio.sleep(0.5)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))

    r, shown, signed = go_through(srv, monkeypatch, UNTITLED["a printed name first"], "Step 6 of 6", then=print_only)
    assert (r.code, signed, shown["Signature*"], shown["Date*"]) == ("agreement_theirs", [], "", ""), (r.reason, shown)


@pytest.mark.parametrize("label", ["Your Name*", "Signature*"])
def test_a_sites_foot_stops_no_ordinary_attestation(srv, monkeypatch, label):
    monkeypatch.setitem(globals(), "FOOTED", True)
    r, _, signed = go_through(srv, monkeypatch, f"<p>{TRUE}</p>" + name_box(label), "Applicant statement")
    assert r.status == "ready" and len(signed) == 1, (r.reason, r.log)


def test_what_the_person_signed_stays_and_the_desk_goes_on(srv, monkeypatch):
    async def sign(applier, r, signed):
        assert r.code == "agreement_theirs" and not signed, r.reason
        await r.page.fill("#your", "A. Rivera, by my own hand")
        applier.resume(r.job_id)
        await until(lambda: r.status not in ("queued", "running") and signed, about=state(r))

    r, _, signed = go_through(srv, monkeypatch, CASES["text, your name"], then=sign)
    assert r.status == "ready" and signed == ["/signed?A.%20Rivera,%20by%20my%20own%20hand"], (r.reason, signed)


def test_carry_on_with_nothing_signed_stops_again(srv, monkeypatch):
    async def carry_on(applier, r, signed):
        applier.resume(r.job_id)
        await asyncio.sleep(0.5)
        await until(lambda: r.status not in ("queued", "running"), about=state(r))

    r, shown, signed = go_through(srv, monkeypatch, CASES["text, your name"], then=carry_on)
    assert (r.code, signed, any(shown.values())) == ("agreement_theirs", [], False), (r.reason, shown)


def test_a_signature_the_page_doesnt_ask_for_is_left_empty_once_they_carry_on(srv, monkeypatch):
    async def carry_on(applier, r, signed):
        assert r.code == "agreement_theirs", r.reason
        applier.resume(r.job_id)
        await until(lambda: signed and r.status not in ("queued", "running"), about=state(r))

    form = TEXT + name_box("Your Name").replace(" required", "")
    r, _, signed = go_through(srv, monkeypatch, form, then=carry_on)
    assert (r.status, signed) == ("ready", ["/signed?"]), (r.reason, r.log)


def test_a_name_the_site_filled_in_itself_is_not_gone_on_with(srv, monkeypatch):
    form = TEXT + name_box("Your Name*", 'value="Alex Rivera"')
    r, _, signed = go_through(srv, monkeypatch, form)
    assert (r.code, signed) == ("agreement_theirs", []) and "filled in already" in r.reason, r.reason


def test_an_ordinary_attestations_name_is_still_typed(srv, monkeypatch):
    form = "<p>I certify that the information in this application is true and complete.</p>" + name_box("Your Name*")
    r, _, signed = go_through(srv, monkeypatch, form, "Applicant statement")
    assert r.status == "ready" and len(signed) == 1, (r.reason, r.log)


def test_no_tool_types_in_a_box_that_signs_one_away(srv):
    """fill_form (Claude's, and the desk's once-answers and refills), autofill and the desk's retype all leave it."""
    async def go():
        tab = await srv.browser.page()
        await tab.set_content(page(TEXT + name_box("Your Name*") + name_box("City*")))
        fields = (await srv.inspect_form())["fields"]
        name = next(f for f in fields if f["label"].startswith("Your"))
        [filled] = (await srv.fill_form([{"id": name["id"], "value": "Alex Rivera"}]))["results"]
        auto = await srv.autofill()
        empty = await tab.input_value("#your")
        await tab.fill("#your", "By my own hand")
        await srv.browser.retype([name["id"]])
        return name, filled, auto, empty, await tab.input_value("#your")

    name, filled, auto, empty, after = run(go())
    assert "arbitration" in name["signs"] and not filled["ok"] and empty == "", (name, filled)
    assert "person's alone" in filled["error"], filled
    assert [f["label"] for f in auto["theirs_to_sign"]] == [name["label"]], auto
    assert name["id"] not in {f["id"] for f in [*auto["filled"], *auto["needs_input"]]}, auto
    assert after == "By my own hand"


@pytest.mark.parametrize("release", [
    "I hereby authorize Example Fab to check this, and I release Example Fab from all claims and liabilities arising "
    "from it.",
    "I authorize Example Fab to ask my prior employers about me and hereby release them from all liability."])
def test_the_card_quotes_the_release_itself_not_a_line_about_clicking(release):
    """Onto Innovation's and Panera's cards (run 52093724087) quoted a harmless line about clicking buttons."""
    words = f"{release}\n(BY CLICKING NEXT BELOW YOU ARE ELECTRONICALLY SIGNING THIS FORM)"
    assert going_on_agrees(words, [], "Next") == release
