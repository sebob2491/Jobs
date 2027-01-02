# Needs you: what the desk stops for and asks

- **Needs you** collects whatever it can't do alone:
  - questions the profile doesn't answer, answered right on the page. Answers are
    remembered in `~/.job-apply/answers.yaml` unless the user unticks "remember".
    A remembered answer fills only the same question, worded the same, and one about
    an employer ("Why do you want to work here?") isn't reused for another company.
    Consent questions default to not remembered. An optional box for the user's ID at the employer
    (a WWID, an employee, worker, badge or personnel number) is asked too, once a job, unless the
    profile says they never worked there; left empty, it isn't asked again for that job (nor at that
    employer, when left empty with "remember" ticked and Save and carry on: clearing that entry from
    answers.yaml, or setting history.employee_ids, undoes it), and an ID given is remembered for that
    employer alone; one whose words may name another organization's ID ("Microchip Employee ID" on
    Intel's form) is never filled by itself, only asked, its answer for that application only. A box the page wouldn't let the desk fill (it timed out) isn't a question: the
    card says "I couldn't fill …";
  - a file the form requires that the profile doesn't hold. Besides the resume and the cover letter,
    the profile's `documents:` can name the user's unofficial transcripts (`transcripts`), a reference
    list (`references`) and certificates, licenses or diplomas (`certificates`), each one file or a list.
    A box asking for one of them gets it (in a box that takes several files, every one the profile has
    of what it names), and never one of these in a box for something else (a resume, a writing sample,
    a letter of reference, a form to sign, a proof of citizenship, eligibility or identity, a DD-214, a
    driver's license); the job's log says each upload. A box asking for a diploma, a license or a
    particular certificate gets only a file whose name says so (suggest naming them for what they are).
    With no reference list file but `references:` entries, the desk lays those out on one page in the
    job's folder and uploads that, only while it holds the entries as they are. Missing one, the card
    asks for it ("Add it in Settings, under Resume and documents, or attach it in the desk's browser
    window"): the user adds the file there themselves (Transcripts, Reference list, Certificates and
    licenses, beside the resume and the usual cover letter), or you set the slot in profile.yaml once
    they say where the file is (references only as the user gives them, never made up), and they
    press Carry on;
  - a dialog open over a form, which the user answers in the desk's browser window before pressing
    Carry on (the boxes behind it are filled after that; the desk also watches that tab, and carries on by itself
    once the user has done the one thing it waits on there, as for a cookie banner it can't decline, an agreement or
    assessment that is theirs, or a greyed step button: it only reads the tab, never presses anything to make it so,
    never watches for a Submit nor goes on onto a page that offers one, never while the user has paused the queue nor
    more than twice for the same stop, and
    never carries on from a page that says the application went in: that card's first button is **Looks sent: mark as
    applied**, the user's own press; a job it carried on by itself waits for the user's own Submit, whatever "Submit
    for me" says). With `settings.accept_notices` (on
    unless the user turns it off; never in practice mode) the desk agrees for the user to an
    employer's notice about AI screening of the application (Eightfold's opens as the resume
    goes up) and to its privacy notice and terms of use (a privacy agreement's "I Accept"
    before the application, a privacy dialog's Ok, a required "I agree to the Privacy notice
    and Terms of use" box), and picks an application's attestation that its information is
    true and complete (or consent to the background check that comes with applying), noting
    each in the job's log (the user turns it off under Settings, Applying: **Agree to required notices and statements for me**). Never a newsletter, job alerts or a talent community. A dialog that
    offers how to start the application's profile (Eightfold's "Create your profile with
    existing information": buttons to upload a resume and to enter the information) isn't a
    notice: its "Enter information" is pressed and the form filled from the profile (never the
    site's reading of the resume, whose guesses could overstate it). Any other dialog over a form still
    stops for the user, and cookie banners keep their own rule. On the card of a required
    terms box left to the user whose text is on the shipped read list, the page may offer **Agree to these same terms next time at** the employer: the user's
    own tick, never yours to press or to answer for them;
  - a sign-up question a site won't go on without an answer to ("Would you like to receive emails about future
    opportunities?" Yes / No): with `settings.decline_sign_ups` (on unless the user turns it off under Settings,
    Applying: **Say No to marketing emails and texts when a site insists on an answer**) the desk picks the one plain No
    (No, No thanks, Decline, Opt out), says so in the job's log and never remembers it. Never a Yes, never a ticked
    box (a required sign-up check box is the user's), and a list with no plain No, or a question that is more than a
    sign-up, is asked on the card as before;
  - sign-ins, bot checks, CAPTCHAs and emailed codes: see [sign-ins.md](sign-ins.md);
  - **Alert me** (Settings, Phone alerts) turns on desktop notifications for jobs that come to
    need the user or are ready to submit, so the desk can be left in the background.
