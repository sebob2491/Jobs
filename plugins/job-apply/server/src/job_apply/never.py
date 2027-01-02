"""What the Job Desk never agrees to, ticks or presses for the person, whichever path asks (CLAUDE.md's "Rules the
product keeps"): a newsletter, job alerts, a talent community, marketing, texts or calls, being contacted or kept on
file for other roles, their data shared or kept, cookies (their own rule), a legal waiver or arbitration, the terms of
employment, more than the background check that comes with applying (a credit report, medical records).

One list, by kind (NEVER), read by every path that agrees, ticks or presses for them through _never_for_them: a
notice, a terms gate and an attestation (settings.accept_notices), a Create Account's terms boxes, its privacy
statement and its consent to other positions (settings.manage_accounts), the live check's test identity, and a
remembered answer given at another employer. Each path kept a list of its own before, and they drifted apart (a
review's structure list, Oct 18): a word added here reaches every path that reads its kind.

Most kinds say what they are wherever they're read (PRECISE). A few hold words that are a sign-up only where one list
read them before 0.3.208 ("text", "partners", "notified" in the paragraph above a bare "I agree"; "receive" or "future"
in a Create Account box's own words), and are read only there (the review of 0.3.208: read everywhere, they refused
"the text box below", "our background screening partners"). Which kinds a path reads, and its exceptions, are said
where it reads."""

from __future__ import annotations

import re
from collections.abc import Collection

# Texts and automated calls to the person (BrassRing's "consenting to Texting or automated calling", Edward Jones' run
# 83; the review of 0.3.165)
CALLS_OR_TEXTS = (r"\btexting\b|\btext (?:messag\w*|me|you)\b|\bcall(?:s|ing)? (?:or|and|&) text\w*\b|autodial\w*|"
                  r"\bautomated (?:calls?|calling|dial\w*|messag\w*|texts?)\b|pre-?recorded|\bwhatsapp\b")
# And the texts themselves, where they're what is sent (Paycom's "Opt in for texts to this number", Ebara's, Konami's:
# a Yes to it was remembered and given at every employer): opted in for, received, got, sent or consented to, or sent to
# a number; never a text to read ("Which texts have you read?", "agree to the following texts")
_TEXTS = (r"\bopt(?:s|ed|ing)?[- ]?in\b[^.;?]{0,20}\b(?:for|to) (?:\w+ ){0,3}?texts\b|"
          r"\b(?:receiv\w*|get(?:ting)?|send\w*|want|(?:consent|agree)\w* to)\b[^.;?]{0,30}(?<!\bthe )(?<!\bthese )"
          r"(?<!\bfollowing )\btexts\b|"
          r"\btexts (?:to|at|on) (?:this|my|your|the) (?:\w+ ){0,2}(?:number|phone|cell|mobile)\b|"
          r"\btext (?:alerts?|updates?|notifications?|reminders?)\b|"
          # (and the short questions that ask for it: "Text opt-in", "OK to text?", "a mobile number we can text?")
          r"\btexts? opt[- ]?in\b|\b(?:ok|okay) to text\b|\btexts (?:ok|okay)\b|"
          r"\bcontact(?:ed)? (?:(?:you|me) )?(?:by|via) text\b|\bwe (?:can|may) text\b")

# The kinds read only where their words were read before 0.3.208 (each path says which it reads)
# - a Create Account box's own words that take in more than the site's terms ("... and receive updates", "... with a
#   third party", "for future vacancies": the review of 0.3.117's wider account terms): its terms boxes and an
#   email-first site's agreement boxes, which must say no more than the terms
BOX_WORDS = "more than the terms"
# - the words of a paragraph that make the bare "I agree" under it a sign-up (the review of 0.3.126's and 0.3.133's):
#   alone, elsewhere, they're ordinary words ("the text box below", "call my references", "notify Acme of any change",
#   "our background screening partners", "how we share your personal information", "Example Staffing", "keeping your
#   personal data secure", "the future vacancies we fill")
PARAGRAPH_WORDS = "a paragraph's sign-up words"
# - the future roles a person is kept on file for, which a certification names as what false statements cost
#   ("... may disqualify me from future opportunities"): read in an agreement's or a notice's words, as before
FUTURE_ROLES = "future roles"
# - what a sign-up sends, beyond the application itself: communications, updates, news, offers ("... and consent to
#   receive email communications from Acme", "... and would like to receive updates": the safety audit of Oct 12), as an
#   attestation and an account's box read them, and the words above a bare "I agree"; a notice's or an agreement's
#   words say so in passing ("you consent to receive communications electronically")
EMAILS = "emails or updates"
# - an email, a message or a text received, beyond the application itself ("... and agree to receive emails"), as an
#   attestation and an account's box read them. Not above a bare "I agree", whose paragraph names the account's own
#   ("You will receive an email to verify your account", "... a one-time passcode by email", "... an email with your
#   username": the reviews of 0.3.133's and 0.3.208)
MAIL = "an email or a message"
# (both read with the words after them: "emails about my application" is no sign-up)
# - more than the background check that comes with applying (a credit report, medical records, ...): read wherever the
#   precise kinds are
BEYOND_CHECK = "more than the background check"
# Job opportunities sent to the person, or the person contacted about them: job alerts in other words, in an agreement's
# own words however deep they sit (Kforce's required privacy agreement, live run 147: "... authorize Kforce to collect,
# transmit, use and store your PI ... including, but not limited to, sending you further information about Kforce job
# opportunities"; "we may contact you about other job opportunities"). Never the application's own ("communicating with
# you about your application", "contact you about this position"), nor being considered for other positions (an account
# form's consent: Northrop's, the owner's call of Oct 10). Read wherever the precise kinds are, and in a terms gate's
# own words (GATE_OWN) and a notice's whole words (ANYWHERE)
JOB_NEWS = "job opportunities sent"
# (its words: a verb that sends, never a noun ("the email you use", "the text you enter"), and never across the person's
# own applying ("each time you apply for job openings", "when the job openings you applied for are filled"), their
# application ("the status of your application for job openings") or equal employment opportunities: the reviews of run
# 147's fixes)
_SENT_NOT_NOUN = r"(?<!\bthe )(?<!\byour )(?<!\bour )(?<!\bthis )(?<!\ba )(?<!\ban )"
_GAP = (r"(?:(?!\byou(?:'ve| have)? (?:apply|applied|use|used|enter|entered|submit\w*|provide\w*)\b|\byour "
        r"application\b|\bequal\b)[^.;])")
_OPENINGS = (r"(?:opportunities|openings|vacancies)\b(?! (?:that |which |for which )?you(?:'ve| have)? "
             r"(?:apply|applied|are applying)\b)")
_SOME = r"(?:any |other |future |new |additional |similar |further |more |relevant )?"
_JOBS = r"(?:job |career |employment |work )"
_NEW = r"(?:other |future |new |upcoming |latest |additional |similar |further |more )"
_JOB_NEWS_WORDS = (
    # "sending you further information about Kforce job opportunities", "send you information regarding employment
    # opportunities" (USAA's, live), "email you new career opportunities"
    rf"{_SENT_NOT_NOUN}\b(?:send(?:s|ing)?|sent|e-?mail(?:s|ed|ing)?|text(?:s|ed|ing)?|forward(?:s|ed|ing)?) "
    rf"(?:to )?(?:you|me)\b{_GAP}{{0,60}}?\b{_JOBS}{_OPENINGS}|"
    # "contact you about other job opportunities" (Caesars', live), "regarding future employment opportunities"
    # (Aristocrat's, live); with "with", only job opportunities (never "with opportunities to give feedback")
    rf"\b(?:contact\w*|reach\w* out to|get(?:ting)? in touch with) (?:you|me)\b{_GAP}{{0,30}}?"
    rf"\b(?:(?:about|regarding|concerning|for|on) {_SOME}{_JOBS}?|with {_SOME}{_JOBS}){_OPENINGS}|"
    # "notify you of other job openings", "inform you of new opportunities", "let you know about future opportunities"
    rf"\b(?:notif(?:y|ies|ied|ying)|inform(?:s|ed|ing)?|let(?:s|ting)? you know) (?:you )?(?:of|about)\b"
    rf"{_GAP}{{0,40}}?\b{_JOBS}?{_OPENINGS}|"
    # "Hear more about career opportunities" (SuccessFactors' account form, which ticks it itself at some employers:
    # Freeport-McMoRan's and Rogers', live, Dec 23 2026), "I'd like to hear about upcoming openings"; never how the
    # person heard of this one ("How did you hear about our job openings?")
    r"(?<!\bdid you )(?<!\byou first )(?<!\bdo you )\bhear (?:more |back )?(?:about|of|regarding) (?:any |our |the )?"
    rf"(?:{_NEW}{{0,2}}{_JOBS}|{_NEW}{{1,2}}){_OPENINGS}|"
    # "Career opportunities by email"
    rf"\b{_JOBS}{_OPENINGS} (?:by|via) (?:e-?mail|text|sms)\b")
# The job picks a site sends: job alerts by other names (Insight Enterprises' "job recommendations by email", live run
# 145; the review of fix-accept-gates)
JOB_PICKS = (r"(?:job|career) (?:recommendations?|matches|suggestions?)\b|"
             r"recommended (?:jobs|roles|positions|openings)\b|"
             r"personali[sz]ed (?:job|career) (?:suggestions?|recommendations?|matches)\b|"
             r"jobs? that match(?:es)? (?:your|my) (?:profile|skills|resume|interests|experience)\b")
# An at-will statement's words that say so only beside employment ("may be terminated at any time, with or without cause
# or notice", "terminable at the will of either party", "for any definite period"), and the words for employment
# ("Either party may end the relationship at any time, with or without cause": the third review of fix-accept-gates)
_AT_WILL_WORDS = (r"(?:with or without (?:cause|notice|reason)|without cause|terminable|at the will of|"
                  r"definite (?:period|term|duration)|at any time,? for any (?:lawful )?reason|for any reason or no "
                  r"reason)")
_EMPLOYED = (r"(?:employ\w*|jobs?|positions?|hir(?:e|ed|ing)|dismiss\w*|discharg\w*|"
             r"(?:end|terminat)\w* (?:the |this |our |my |your |their )?(?:employment |working )?relationship)")

# A non-compete or a non-solicitation agreement, however it's spelled: "non-compete", "noncompete", "non compete",
# with a non-breaking hyphen or a dash, "non-competition", "non-solicitation"; never inside a word ("Shannon solicits",
# "Lebanon competes") nor "noncompetitive" (a federal job's "noncompetitive appointment"): the review of
# fix-notice-source
_RESTRICTS = r"\bnon[-\u2010\u2011\u2012\u2013\u2014\s]?(?:compet(?:es?|itions?)\b|solicit\w*)"
# A promise not to compete with an employer or solicit its people or business, in other words ("You agree not to
# solicit Example Corp's customers", "You will not solicit our clients", "a covenant not to solicit employees", "refrain
# from competing with Example Corp", "Employees may not compete with Example Corp"); never a privacy policy's or a fraud
# warning's ("We will not solicit personal information from children", "Example Corp will not solicit payment from
# applicants", "Recruiters must not solicit fees") nor a sweepstakes' ("... may not compete in this sweepstakes"): the
# reviews of fix-notice-source. ("not to compete" alone was main's, and stays.)
_DIRECTLY = r"(?:,?\s+(?:either\s+)?directly\s+or\s+indirectly,?)?"
_PROMISE_NOT = rf"(?:\bnot\s+to|\b(?:will|shall|may|must)\s+not|\brefrain\w*\s+from){_DIRECTLY}"
_WHEN = r"(?:current|former|existing|past|prospective)"
_SOLICITED = (r"(?:any\s+(?:of\s+)?)?(?:(?:our|its|their|your|[\w.&-]+(?:\s+[\w.&-]+){0,3}?['\u2019]s)\s+)?"
              rf"(?:{_WHEN}\s+(?:or\s+{_WHEN}\s+)?)?"
              r"(?:employees?|customers?|clients?|staff|personnel|business|accounts?|vendors?|suppliers?)\b")
_NOT_TO = (rf"\bnot to compete\b|{_PROMISE_NOT}\s+compet\w*{_DIRECTLY}\s+(?:with|against)\b|"
           rf"{_PROMISE_NOT}\s+solicit\w*(?:\s+(?:or|and(?:/or)?)\s+\w+)?{_DIRECTLY}\s+{_SOLICITED}")
# An abbreviation's stop, which ends no clause ("hold Example Inc. harmless", "Example L.L.C.", "Example U.S.")
_ABBREVIATED = r"\b(?:inc|corp|co|ltd|llc|l\.l\.c|u\.s|no|e\.g|i\.e|etc)\."
_HOLD = r"\b(?:holds?|holding|held)\b"
_RELEASES = r"\b(?:releas|discharg)\w*"

# By kind, in the order a match is named. Every word each path's own list held before is here (the tests keep those
# lists, word for word, and check each path still refuses them)
NEVER: dict[str, re.Pattern[str]] = {kind: re.compile(words, re.I | re.S) for kind, words in {
    # a legal waiver, however deep in a notice's words it sits: an arbitration agreement, a jury trial waived, a
    # non-compete (the review of 0.3.165). Whole words: the agreements' and notices' own list read "waive" and "jury"
    # inside any word before 0.3.208, which found only "injury" and "perjury" ("waiver", "waived" begin with it), and
    # that reach was dropped on purpose (Oct 18): a notice of a work-related injury, or a certification under penalty
    # of perjury, is no waiver
    # (and a programme of it by another name: "the Dispute Resolution Agreement", "our dispute resolution program", "a
    # Mutual Agreement to Resolve Disputes": the review of the look's page rules. Never the "dispute resolution
    # provider" or "process" a privacy notice names for a complaint about the person's data)
    # ("arbitraje", and "renuncio a mi derecho a un juicio por jurado": some chains' apply pages are in Spanish too)
    "arbitration": r"arbitrat|\barbitraje\b|\bdispute[- ]resolution (?:agreements?|polic(?:y|ies))\b|"
                   r"\b(?:agree\w*|bound|binding)\b[^.]{0,60}\bdispute[- ]resolution (?:\(\w+\) )?"
                   r"(?:program|plan|process|procedure)\b|"
                   r"\bagreements? to resolve (?:(?:all|any|employment|legal|our) )?(?:disputes?|claims?)\b",
    # (and a release from liability, a class or collective action given up, an agreement not to compete, a shorter
    # time to sue: the review of fix-accept-gates; and a restrictive covenant, an indemnity given ("agree to
    # indemnify", never "professional indemnity insurance"), and someone held harmless in so many words within one
    # clause, "hold Example Inc. harmless", "shall be held harmless": the review of fix-notice-source; and a release
    # from damages, a promise not to hold someone liable, a discharge from claims: the review of the look's page rules)
    "waiver": rf"\bwaive|\bjury\b|\bjuicio (?:por|con|ante) (?:un )?jurado\b|\brenunci\w+\b[^.]{{0,60}}\bderechos?\b|"
              rf"{_RESTRICTS}|{_NOT_TO}|\brestrictive covenants?\b|"
              r"\bindemnif(?:y|ies|ied|ying|ication)\b|"
              # (from the nearest "hold" before it: from each of a page's, one said over and over took half a second)
              rf"{_HOLD}(?:(?!{_HOLD})(?:{_ABBREVIATED}|[^.;:!?])){{0,250}}?\bharmless\b|"
              r"\breleas\w*\b[^.]{0,80}\b(?:from|of) (?:any |all )?(?:and all )?(?:liabilit\w*|claims?|damages)\b|"
              r"\bdischarg\w*\b[^.]{0,80}\bfrom (?:any |all )?(?:and all )?(?:liabilit\w*|claims?)\b|"
              # (and past a long list of who is released, within the sentence, its semicolons too: "I release Example
              # Fab; its agents; and all persons that give it information about me from all liability"; read from the
              # nearest such word before it. So far apart, only from "any" or "all" of it: "We may release your personal
              # information in response to a subpoena, ... or to defend us from claims" gives nothing up)
              rf"{_RELEASES}(?:(?!{_RELEASES})(?:{_ABBREVIATED}|[^.!?])){{0,600}}?"
              r"\bfrom (?:any and all |any |all )(?:liabilit\w*|claims?|damages)\b|"
              # (or from plain "liability", the person's to release: "I release the Company, its parents, ... and
              # references from liability for giving this information"; never what a release of data protects it from)
              rf"{_RELEASES}(?:(?!{_RELEASES}|\b(?:protect|defend|shield)\w*)(?:{_ABBREVIATED}|[^.!?])){{0,600}}?"
              r"\bfrom (?:\w+ ){0,2}liabilit\w*|"
              r"\bnot (?:to )?hold\b[^.;:!?]{0,80}\b(?:liable|responsible)\b|"
              # (a discharge of claims, a promise not to sue, a court given up, a claim brought alone or not at all, and
              # one way alone to settle one: the second look at 0.4.89's signing)
              r"\bdischarg\w*\b[^.]{0,80}\bof (?:any and all|any|all) (?:liabilit\w*|claims?)\b|"
              r"\b(?:not|never) (?:to )?sue\b|\bnot be able to sue\b|"
              r"\b(?:giv\w+ up|surrender\w*|forfeit\w*)\b[^.]{0,60}\b(?:go to court|trial|right to sue)\b|"
              r"\bin (?:an?|my|your|their|his or her) individual capacity\b|"
              r"\bnot as (?:an? |any )?(?:member|part|representative)s? (?:of|in) (?:an?|any) (?:\w+ or )?"
              r"(?:class|group)\b|"
              r"\bonly way to (?:resolve|settle|decide)\b[^.]{0,40}\b(?:claims?|disputes?)\b|"
              r"\bclass(?: or collective)? actions?\b|\bclass[- ]wide\b|\bcollective actions?\b|"
              r"\b(?:class or collective|class,? collective,? (?:or|and|and/or) representative) "
              r"(?:proceedings?|basis|actions?|claims?)\b|\bcovenants? not to sue\b|"
              r"\b(?:lawsuits?|suits?|claims?|actions?)\b[^.]{0,60}\b(?:filed|brought|commenced)\b[^.]{0,30}"
              r"\b(?:within|no (?:more|later) than)\b|"
              r"\bstatutes? of limitations?\b",
    # the terms of employment, never a site's terms of use: an at-will statement, "the terms and conditions of my
    # employment", an employment agreement (BrassRing's "Employment At Will" step, Edward Jones' run 89); and an at-will
    # statement in other words ("may be terminated at any time, with or without cause or notice", "terminable at the
    # will of either party", "may end my employment at any time for any reason", no contract for a definite period: the
    # review of fix-accept-gates)
    "at-will": r"\bat[- ]will\b|\b(?:terms|conditions)\b[^.]{0,30}\bof (?:my |your |this |the )?employment\b|"
               r"\bemployment (?:agreement|contract)\b|\bcontract of employment\b|"
               r"\b(?:end|terminate)\w* (?:my |your |the )?employment(?: relationship)? at any time\b|"
               # (these in a sentence about employment alone: a privacy policy "may be updated at any time with or
               # without notice", an account "terminated for any reason or no reason under these Terms of Use": the
               # second review of fix-accept-gates)
               rf"\b{_EMPLOYED}\b[^.]{{0,100}}\b{_AT_WILL_WORDS}\b|\b{_AT_WILL_WORDS}\b[^.]{{0,100}}\b{_EMPLOYED}\b",
    # a sign-up in so many words, however deep in a notice ("By clicking Accept you also join our Talent Community");
    # and job picks sent by email, in either order ("You will also receive job recommendations by email": Insight
    # Enterprises' "Data Privacy Agreement", live run 145; "We'll email you job matches": the review of
    # fix-accept-gates)
    "signs up": r"\b(?:join\w*|subscrib\w*|sign(?:s|ed|ing)? (?:you )?up|receiv\w*|enrol\w*|added to|opt(?:s|ed)? "
                r"(?:you )?in)\b.{0,60}?\b(?:talent (?:community|network|pool)|candidate (?:community|network)|"
                r"newsletters?|job alerts?|marketing|promotion\w*)|"
                rf"\b(?:receiv\w*|e-?mail\w*|send\w*|deliver\w*)\b[^.]{{0,40}}\b(?:{JOB_PICKS})|"
                rf"\b(?:{JOB_PICKS})[^.]{{0,40}}\b(?:e-?mail\w*|inbox|sent to you|send you|delivered to you)\b",
    # (and career updates or news: a newsletter by another name, the review of run 144's fixes)
    "newsletter": r"newsletter|mailing list|subscri|\bcareers? (?:updates|news)\b",
    # (and job picks the person receives, gets or is sent, or by email, and the plainer kinds of them in any words: job
    # alerts by another name, the review of fix-accept-gates. Not job recommendations on the site alone: "we provide
    # job recommendations to you" is how it works)
    # (and "Receive new job posting notifications", the same form's other tick)
    "job alerts": r"job alerts?|alerts? by e-?mail|e-?mail alerts?|notify me|similar (?:jobs|openings|roles)|"
                  r"\bjob (?:(?:posting|opening|vacancy) )?notifications?\b|"
                  rf"\b(?:receiv\w*|get|send\w*|e-?mail\w*|deliver\w*)\b[^.]{{0,40}}\b(?:{JOB_PICKS})|"
                  rf"\b(?:{JOB_PICKS})[^.]{{0,40}}\b(?:e-?mail\w*|inbox|sent|send|delivered)\b|"
                  r"\bjob matches\b|\brecommended (?:jobs|roles|positions|openings)\b|"
                  r"\bpersonali[sz]ed (?:job|career) (?:suggestions?|recommendations?|matches)\b|"
                  r"\bjobs? that match(?:es)? (?:your|my) (?:profile|skills|resume|interests|experience)\b",
    # (more than one: "an email about your application for this job opportunity" is the application's own)
    JOB_NEWS: _JOB_NEWS_WORDS,
    # (and a candidate community: a talent community by another name, the review of run 144's fixes)
    "talent community": r"talent (?:community|network|pool)|candidate (?:community|network)|stay informed|keep me",
    "marketing": r"marketing|promotion|campaigns?",
    "offers": r"offers",
    EMAILS: r"\breceiv\w*\b.{0,40}\b(?:communications?|updates?|news\w*|offers)\b|"
            r"\b(?:e-?mail|marketing|promotional) communications?\b|\bupdates? (?:about|on|from)\b",
    MAIL: r"\breceiv\w*\b.{0,40}\b(?:e-?mails?|messages?|information about|texts?)\b",
    "texts or calls": CALLS_OR_TEXTS + r"|text messages?|\bsms\b|" + _TEXTS,
    "being contacted": r"contact(?:ed)? me|be contacted|send me",
    "other roles": r"other (?:\w+ )?(?:roles|positions|jobs|openings|opportunities)",
    FUTURE_ROLES: r"future (?:job |career )?(?:opportunities|openings|roles|positions)",
    # (and "the sharing of my information with third parties": the review of fix-accept-gates)
    "their data shared": r"share my|\bshar\w* (?:of )?my\b|affiliat",
    # more than the background check that comes with applying, which CLAUDE.md's attestation names alone: a consumer
    # credit report, medical records, a former employer's records, a social media review (the review of
    # fix-accept-gates). Not "the company may call my references", an attestation's own words (the review of 0.3.208)
    BEYOND_CHECK: r"\bconsumer (?:credit )?reports?\b|\b(?:obtain|procur|request|run|pull|review|access)\w*\b[^.]{0,40}"
                  r"\bcredit (?:reports?|histor\w*|checks?|records?)\b|\bmedical (?:records?|histor\w*)\b|"
                  r"\b(?:releas|disclos|obtain|access)\w*\b[^.]{0,40}\bmedical (?:information|data)\b|"
                  r"\b(?:contact|call)\w*\b[^.]{0,40}\b(?:former|previous|past|prior) employers?\b|"
                  r"\b(?:former|previous|past|prior) employers?\b[^.]{0,60}\b(?:releas|provid|disclos)\w*\b|"
                  r"\bsocial media (?:accounts?|profiles?|activit\w*|presence|posts?|review)\b|"
                  r"\breview\w*\b[^.]{0,40}\bsocial media\b",
    "their data kept": r"keep (?:my|your) (?:profile|information|data|resume)|retain (?:my|your)",
    # the person's profile shown to employers who search for people (NEOGOV's Access Membership: "Become an Access
    # Member and let employers find you", "Yes, let employers find me.": the review of 0.3.252)
    "profile shown": r"\b(?:employers?|agencies|recruiters) (?:can |could |may |to )?find (?:you|me)\b|\bsearchable\b|"
                     r"\bvisible to (?:employers|recruiters|agencies)\b|"
                     r"\blet (?:employers|agencies|recruiters) (?:find|see|search)\b",
    "cookies": r"cookie",
    PARAGRAPH_WORDS: r"\btexts?\b|\bcalls?\b|\balerts?\b|\bnotif(?:y|ied|ications?)\b|partners|staffing|share your|"
                     r"recruit\w* agenc|\be-?mail (?:me|you)\b|\bopt(?:ing)?[- ]in\b|stay (?:connected|in touch)|"
                     r"\breceiv\w*\b.{0,40}\b(?:news\w*|offers|updates?|alerts?|promotions?|(?:job|career) "
                     r"opportunities|marketing)\b|talent database|careers? (?:community|network)|"
                     r"future (?:\w+ )?vacanc|keep(?:(?!keep)\w)* (?:my|your) (?:personal )?data|"
                     # a sign-up's mail in plain words ("You will receive emails about new jobs", "... a monthly email
                     # digest of new openings": the last check of 0.3.208), never the account's or the application's
                     r"\b(?:e-?mails?|digest|messages?)\b[^.]{0,40}\b(?:new (?:jobs|openings|positions|roles)|"
                     r"openings|opportunities|events)\b",
    BOX_WORDS: r"receiv\w*|e-?mails?|updates?|notifications?|messages?|partners?|third[- ]part|future|talent pool|"
               r"retain|retention",
}.items()}

# The kinds whose words say what they are wherever they're read: every path that agrees for the person reads these
PRECISE = frozenset(NEVER) - {BOX_WORDS, PARAGRAPH_WORDS, FUTURE_ROLES, EMAILS, MAIL}
# What a long notice's or page's words are read for wherever in them they sit: a legal waiver, and a sign-up in so many
# words, job opportunities sent among them. The rest of such words name the employer's practices (its affiliates, its
# marketing, its cookies: APS's privacy statement, live) and the other positions it may suggest (Micron's AI notice,
# live), so they're read where the notice says what it is (its heading, its opening)
ANYWHERE = frozenset({"arbitration", "waiver", "signs up", JOB_NEWS})
# What a terms gate's whole page is read for (pipeline._terms_gate): a legal waiver
GATE_PAGE = frozenset({"arbitration", "waiver"})
# and what its own words are (the frame that holds its button: a framed application's, never the careers page around
# it, whose own "Join our talent network" or job alerts widget isn't the gate's, Charles Schwab's, live, Oct 10): job
# opportunities sent (Kforce's privacy agreement, run 147)
GATE_OWN = frozenset({JOB_NEWS})

# ------------------------------------------------------------------ employment at will, said and nothing more
# With settings.accept_notices the desk takes a statement that employment is at will, for no fixed term, or may end at
# any time with or without cause or notice, as it does the terms and the attestation it stands with (the owner's call,
# Jan 1 2027: Albertsons' stopped an application). _never_for_them still names every one of them "at-will", so no path
# agrees to one by itself: the paths that act for that setting take the plain ones out first (without_at_will), and a
# caller asks at_will_alone (review_check.py) of what stands beside them. An allowlist: a sentence with a word that
# isn't one of a plain statement's stays, and is the person's.
# (the terms of the job themselves, an employment agreement or contract: the person's, but where the sentence says
# there is none, or names one as what alone could change it, "unless otherwise provided by a ... written employment
# agreement")
_ITS_TERMS = re.compile(r"\b(?:terms|conditions)\b[^.]{0,30}\bof (?:my |your |this |the )?employment\b|"
                        r"\bemployment (?:agreement|contract)\b|\bcontract of employment\b", re.I)
_A_CONTRACT = r"\b(?:employment (?:agreement|contract)|contract of employment)s?\b"
_NO_CONTRACT = re.compile(
    r"\b(?:no|not|nor|neither|nothing|unless|except|other than)\b"
    r"(?:(?!\bbut\b|\b(?:i|you|and|hereby) (?:\w+ )?(?:agree|accept|sign)\w*\b)[^.;!?\n]){0,160}?" + _A_CONTRACT, re.I)
_AT_WILL_SAID = re.compile(
    r"\bat[-\s\u2010-\u2015]will\b|"
    r"\b(?:end|terminate)\w* (?:my |your |the )?employment(?: relationship)? at any time\b|"
    r"\bfor no (?:specific|specified|fixed|definite|set|particular) (?:term|period|duration|length)\b|"
    rf"\b{_EMPLOYED}\b.{{0,100}}\b{_AT_WILL_WORDS}\b|\b{_AT_WILL_WORDS}\b.{{0,100}}\b{_EMPLOYED}\b", re.I | re.S)
# The words of a plain statement (beside them only a name: a word with a capital)
_PLAIN_WORDS = frozenset("""
    a about above accept acceptance accepted accepting accordance accurate acknowledge acknowledgement acknowledging
    acknowledgment act advance agree agreed agreeing agreement agreements all also alter altered am an and any
    applicable applicant applicants application applied apply applying are arrangement as associate associates
    assurance at at-will authority authorized aware bank bargaining basis be been being below between both but by
    can cannot cause ceo certify changed check checking chief clicking collective company conditions consents considered
    constitute constitutes construed continuance continue continued contract contracts contractual contrary
    corporation correct could create created creates definite designee director discretion dismiss dismissal
    dismissed district do document does duly duration during each either employ employed employee employees employer
    employment end ended ending ends enter entered entitled except exception execute executed executive exist
    existence express expressed false fixed follow following for foregoing form from further future given guarantee
    guaranteed guarantees had handbook has have he her hereby herein him hire hired hiring his however human i if
    implied in indefinite indicate intended interpreted interview into is it its job law lawful laws legal legally
    length made make makes making manager manual mark marking may me member mere modified modify must mutual my
    myself nature neither no none nor not nothing notice notices notwithstanding of offer offered officer on only
    option or oral orally organization other otherwise our own part particular parties party period permitted person
    policies policy position practice practices president prior privacy procedure procedures prohibited promise
    promises provided purpose put read reason reasons receive received recognize regardless relationship remain
    representation representations representative representatives resign resignation resources said says school
    selecting
    set shall she should sign signed signing sole specific specified state stated statement statements status store
    subject submit submitting such supervisor team term terminable terminate terminated terminates termination terms
    than that the their them there therefore these they this those time to true under undersigned understand
    understanding understood unless until upon us valid verbal union vice voluntarily warning was we when whenever where
    whether which while who will with within without would writing written yes you your yourself
    """.split())
# What is never a plain statement's, in any sentence beside one: pay, its cuts and what is taken from it or paid back,
# the work changed, what the person knows, makes or owes the employer after
_PAY = r"(?:pay|paychecks?|payroll|wages?|salary|salaries|compensation|earnings|bonus\w*|commissions?|benefits|tips)"
_ITS_WORK = r"(?:hours|duties|schedules?|shifts?|positions?|job title|location|working conditions|responsibilities)"
_CHANGED = (r"(?:chang\w*|reduc\w*|cut|cuts|cutting|modif\w*|decreas\w*|lower\w*|adjust\w*|alter\w*|reassign\w*|"
            r"demot\w*)")
OTHER_JOB_TERMS = re.compile("|".join((
    rf"\b{_PAY}\b[^.;!?\n]{{0,80}}\b{_CHANGED}\b", rf"\b{_CHANGED}\b[^.;!?\n]{{0,80}}\b{_PAY}\b",
    rf"\b{_ITS_WORK}\b[^.;!?\n]{{0,60}}\b{_CHANGED}\b", rf"\b{_CHANGED}\b[^.;!?\n]{{0,60}}\b{_ITS_WORK}\b",
    r"\bdeduct\w*", r"\bgarnish\w*", rf"\bwithh(?:o|e)ld\w*\b[^.;!?\n]{{0,60}}\b{_PAY}\b", r"\bforfeit\w*",
    r"\brepay\w*", r"\bpa(?:y|id|ying) back\b", r"\bclaw(?:ed|ing)?[- ]?back\b", r"\brecoup\w*",
    r"\bliquidated damages\b",
    r"\b(?:collect|recover|offset|set off)\w*\b[^.;!?\n]{0,80}\bfrom (?:my|your|the|any|an employee's) "
    r"(?:(?:final|last|next|future|regular) )?"
    r"(?:pay|paychecks?|checks?|wages?|salary|earnings|compensation)\b(?! (?:history|records?|stubs?))",
    r"\breimburs\w*\b[^.;!?\n]{0,40}\b(?:company|employer|us|cost)", r"\btraining costs?\b",
    r"\bconfidential\w* (?:agreement|obligation|and proprietary|or proprietary|information|business)",
    r"\bconfidentiality\b",
    r"\b(?:keep|hold|maintain|treat)\b[^.;!?\n]{0,80}\b(?:confiden\w*|secret)", r"\bnon[-\s\u2010-\u2015]?disclos",
    r"\b(?:will|shall|must|may|agree) not (?:to )?(?:\w+ )?(?:disclose|divulge|reveal)\b", r"\btrade secrets?\b",
    r"\bproprietary\b", r"\binventions?\b", r"\bintellectual property\b", r"\bpatent", r"\bwork product\b",
    r"\bworks? (?:made )?for hire\b", r"\bassign\w*\b[^.;!?\n]{0,60}\b(?:rights?|title|interest)\b",
    r"\bmoonlight", r"\boutside (?:employment|work|business)\b", r"\bcompet(?:e|es|ing|itors?)\b")), re.I)
# and what turns a statement in the same words round: a term served, notice the person has to give, a job that isn't at
# will
_TURNED = re.compile(
    r"\bnot (?:\w+ )?at[-\s\u2010-\u2015]will\b|"
    r"\b(?:shall|will|must|may|can|could|should|agree|agrees|do|does)(?: not| never|not)\b[^.;!?\n]{0,60}"
    r"\b(?:terminate|end|resign|leave|separate)\b|"
    r"(?<!\bor )\b(?:with|upon|on|only) (?:\w+ )?(?:prior|advance|written)\b[^.;!?\n]{0,20}\bnotice\b", re.I)
_A_TERM = re.compile(r"\b(?:definite|fixed|specific|specified|particular|set) (?:period|term|duration|length)\b", re.I)
_NO_TERM = re.compile(r"\b(?:no|not|nor|neither|nothing|without)\b[^.;!?\n]{0,120}?" + _A_TERM.pattern, re.I)
_PIECE = re.compile(r"((?<=[.!?;])\s+|\n+)")
_TERMINATED_TOO = re.compile(r"\band (?:my |your )?compensation(?= (?:can|may) be (?:terminated|ended)\b)", re.I)


# A claim about the person beside it ("that I am legally authorized", "I have not been employed here"), but that they
# have read or received it, or what holds once they're hired
_NOT_A_CLAIM = re.compile(
    r"\b(?:if|when|once|should|unless) I (?:am|have been) (?:\w+ )?(?:employed|hired|offered|selected)\b|"
    r"\bI (?:have |had |'ve )(?:carefully )?(?:read|received)\b", re.I)
_OWN_CLAIM = re.compile(
    r"\bI(?:, the (?:undersigned|applicant),)?(?: (?:\w+ly|also|hereby|do|did))?(?: (?:not|never))?"
    r"(?: (?:am|was|have|had)|'m|'ve)\b|"
    r"\b(?:and|or|but|nor),? (?:\w+ly )?(?:am|was|have(?! (?:read|received)))\b", re.I)
# and what is agreed to beside it: to stay on, a contract, the employer's own way of settling things
_STAYS_ON = re.compile(r"\b(?:shall|will|must|agree to)(?: \w+ly)?(?: not)? (?:remain|continue)\b"
                       r"(?! (?:to be )?(?:an? )?at[-\s\u2010-\u2015]will\b)", re.I)
_A_BINDING = re.compile(r"\b(?:is|are|be|constitutes?|creates?|forms?) (?:a |an )(?:\w+ )?contract\b", re.I)
_NEGATED = re.compile(r"\b(?:no|not|nor|neither|nothing)\b", re.I)
_SUBMITS_TO = re.compile(r"\bsubmit(?:s|ted|ting)? to\b|\b(?:legal|dispute|grievance) (?:procedure|process)", re.I)
# A name may stand in a plain statement only as the employer's: "with X", "by X", "X is an at-will employer", and never
# as what is agreed to or a thing's name ("the Employee Solutions Program", "a Credit Check")
_NAMED_AS = re.compile(r"\b(?:with|by|at)\s+(?:the\s+)?$", re.I)
_TAKEN_ON = re.compile(r"\b(?:bound|abide|comply|compliance|accordance|agree\w*|accept\w*)\s+(?:with|by|at)\s+"
                       r"(?:the\s+)?$", re.I)
_A_THING = re.compile(r"(?:program|plan|agreement|procedure|process|polic(?:y|ie)|check|screen|test|rule|handbook|"
                      r"arrangement|term)s?", re.I)
# (an agreement or a contract taken on beside it, in plain words: "I agree to the Employee Agreement"; one the sentence
# says there is none of is _NO_CONTRACT's)
_TAKES_ON = re.compile(r"\b(?:agree(?:s|ing)? (?:to|with)|accept\w*|enter\w* into|sign(?:s|ing)?)\b"
                       r"(?:[^\w.;!?\n]+[\w'-]+){0,5}?[^\w.;!?\n]+(?:agreements?|contracts?)\b|"
                       r"\b(?:will|shall|must|agree) not (?:to )?sign\b|"
                       r"\backnowledges? (?!that\b|and\b)(?:[\w'-]+ ){0,4}?(?:agreements?|contracts?)\b", re.I)
# (but who may make one for the employer, "no supervisor has authority to enter into any agreement contrary to this",
# "only the President may enter into an agreement", and what would change it, "unless I and the Company sign a written
# agreement": nothing taken on)
_WHO_MAY = re.compile(
    r"\b(?:no|nobody|only)\b(?:(?!\b(?:I|me|my|you|your|we|but|agree\w*|employees?|applicants?|associates?)\b)[^.;!?\n]){0,120}?"
    r"\b(?:authority to|may|can|authori[sz]ed to) enter into (?:any|an|a) (?:\w+ )?(?:agreement|contract)\b|"
    r"\bunless (?:(?:I|we|both|and|the|an?|of|company|employer|parties|president|officer) ){1,8}"
    r"signs? a (?:written )?(?:agreement|contract)\b", re.I)
_IS_THE_EMPLOYER = re.compile(r"\s+is an at[-\s\u2010-\u2015]will employer\b", re.I)


# (the site's own documents, no one's name)
_SITE_DOCUMENT = re.compile(r"\bTerms of (?:Use|Service)\b")


def _the_employers_name(said: str, start: int, end: int) -> bool:
    """Do the words said[start:end], none of them a plain statement's, stand as the employer's name and no more?"""
    following = re.match(r"(?:'s)?\W*([^\W\d_]*)", said[end:])
    if any(_A_THING.fullmatch(w) for w in [*re.findall(r"[^\W\d_]+", said[start:end]),
                                            following.group(1) if following else ""]):
        return False
    before = said[:start]
    return bool(_IS_THE_EMPLOYER.match(said, end) or _NAMED_AS.search(before) and not _TAKEN_ON.search(before))


def _plain_at_will(said: str) -> bool:
    """Is this one sentence a statement that employment is at will, and nothing else: every word of it one of such a
    statement's (_PLAIN_WORDS) or a name's, no terms of the job beside it, and no employment contract but one it says
    there isn't, or that alone could change it?"""
    said = said.replace("\u2019", "'")
    if not _AT_WILL_SAID.search(said) or OTHER_JOB_TERMS.search(said) or said.rstrip(" *").endswith("?") \
            or _TURNED.search(said) or _A_TERM.search(_NO_TERM.sub(" ", said)) \
            or _ITS_TERMS.search(_NO_CONTRACT.sub(" ", said)) \
            or _never_for_them(said, but={"at-will", BOX_WORDS}):  # (a right given up by a name: "Arbitration")
        return False
    if _OWN_CLAIM.search(_NOT_A_CLAIM.sub(" ", said)) or _STAYS_ON.search(said) or _SUBMITS_TO.search(said) \
            or _TAKES_ON.search(_WHO_MAY.sub(" ", _NO_CONTRACT.sub(" ", said))) \
            or any(not _NEGATED.search(said, 0, m.start()) for m in _A_BINDING.finditer(said)):
        return False
    said = _SITE_DOCUMENT.sub("terms", _TERMINATED_TOO.sub(" ", said))
    found = list(re.finditer(r"[^\W_]+(?:['-][^\W_]+)*", said))
    words = [m.group() for m in found]
    unknown = [m for m in found
               if not {re.sub(r"'s?$", "", p) for p in re.split(r"(?<!\bat)-", m.group().lower())} <= _PLAIN_WORDS]
    others = [m.group() for m in unknown]
    names: list[list[int]] = []  # (each run of them: "Example Fab", "Acme Foods, LLC")
    for m in unknown:
        between = said[names[-1][1]:m.start()] if names else None
        if between is not None and (re.fullmatch(r"(?:'s)?(?: ?& ?| )", between)
                                    or between == ", " and m.group() in ("LLC", "Inc", "Ltd", "LP", "Corp", "Co")):
            names[-1][1] = m.end()
        else:
            names.append([m.start(), m.end()])
    if not all(_the_employers_name(said, start, end) for start, end in names):
        return False
    # (a name has a capital where the words around it have none: in a line all in capitals it can't be told)
    return not others or len(others) <= 6 and all(w[0].isupper() for w in others) \
        and sum(w[0].islower() for w in words) > 2 * len(others)


def says_at_will(text: str) -> bool:
    """Do these words hold a plain at-will statement (_plain_at_will)?"""
    return any(_plain_at_will(piece) for piece in _PIECE.split(text or ""))


def without_at_will(text: str) -> str:
    """These words less their plain at-will statements (_plain_at_will), every other sentence as it was."""
    return "".join("" if _plain_at_will(piece) else piece for piece in _PIECE.split(text or ""))



def _about_the_application(tail: str) -> bool:
    """Do the words after "receive emails" say they're about the application itself, and nothing more ("... about my
    application status", not "... about my application and other opportunities": the review of 0.3.126's)? Mail of
    another kind may come first ("... emails and updates about my application": the last check of 0.3.208)"""
    own = re.match(r"(?:\W*(?:and|or|&) (?:e-?mails?|updates?|messages?|communications?|notifications?)\b)*"
                   r"\W*(?:about|regarding|on|concerning) (?:the status of )?(?:my|this|the|your) application"
                   r"(?: status| process)?(?P<rest>.*)", tail, re.I | re.S)
    if own is None:
        return False
    rest = own["rest"]
    return not re.match(r"\s*(?:and|or|&|as well)\b", rest, re.I) \
        and not re.search(r"other|opportunit|jobs|offers|roles|positions|newsletter|events", rest[:120], re.I)


_CALLS_WORDS = re.compile(CALLS_OR_TEXTS + r"|text messages?|\bsms\b", re.I)
_CLAUSE_END = re.compile(r"[.;?!\n]")
_MAY_BE_SENT = re.compile(r"\b(?:you|we) (?:may|might|will|can|could)\b(?! text\b)|\bwe send\b", re.I)
_SAYS_YES = re.compile(r"\b(?:agree\w*|consent\w*|opt\w*|permi\w*|authori[sz]\w*|accept\w*|acknowledg\w*|allow\w*|"
                       r"want|wish|like|sign\w*|enrol\w*|subscrib\w*|by (?:\w+ ){0,2}?\w+ing)\b", re.I)
_VERIFYING = re.compile(r"\bto (?:verify|confirm) (?:your |the )?(?:account|identity|sign[- ]?up|registration|phone|"
                        r"(?:phone |mobile )?number|e-?mail)\W*$", re.I)


def _texts_in_passing(text: str) -> bool:
    """Do the words speak of texts (_TEXTS) only as what the site's own account or this application sends, in the site's
    voice, with nothing asked or agreed to in that clause ("We may send texts to your phone to verify your account",
    "You may get text notifications about your application status")?"""
    if _CALLS_WORDS.search(text):
        return False
    for m in NEVER["texts or calls"].finditer(text):
        end = _CLAUSE_END.search(text, m.end())
        said = text[max(text.rfind(stop, 0, m.start()) for stop in ".;?!\n") + 1:end.start() if end else len(text)]
        if end and end[0] == "?" or not _MAY_BE_SENT.search(said) or _SAYS_YES.search(said) \
                or not (_VERIFYING.search(said) or _about_the_application(text[m.end():end.start() if end else None])):
            return False
    return True


def _never_for_them(text: str, *, only: Collection[str] | None = None, but: Collection[str] = ()) -> str | None:
    """The first kind (NEVER's) these words hold of what the desk never agrees to, ticks or presses for the person, or
    None. The paths ask only whether there's one; the kind is what the tests hold each path to, kind by kind. `only`
    reads just those kinds, `but` all the others: each path says which it reads, and its own exceptions."""
    for kind, words in NEVER.items():
        if kind in but or only is not None and kind not in only:
            continue
        if kind in (EMAILS, MAIL):
            if any(not _about_the_application(text[m.end():]) for m in words.finditer(text)):
                return kind
        elif words.search(text) and not (kind == "texts or calls" and _texts_in_passing(text)):
            return kind
    return None
