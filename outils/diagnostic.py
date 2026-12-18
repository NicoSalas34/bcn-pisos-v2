"""Checks the secrets without ever printing them.

- Gmail (IMAP): logs in, counts messages by sender domain, keeps the last 5 raw e-mails per domain,
  encrypted with BCN_CLE into diagnostic/courriels.tar.chiffre (decrypted locally with .cle).
- Anthropic: one 5-token call to Haiku.
Prints only counts, sender domains and error *types*.
"""
import email
import email.utils
import imaplib
import io
import os
import tarfile
from collections import defaultdict
from pathlib import Path

from bcn_pisos import coffre


def gmail() -> None:
    adresse = os.environ["GMAIL_ADRESSE"].strip()
    mdp = os.environ["GMAIL_MOT_DE_PASSE"].replace(" ", "").strip()
    try:
        m = imaplib.IMAP4_SSL("imap.gmail.com")
        m.login(adresse, mdp)
    except Exception as exc:  # print Gmail's bracketed code only, and the *shape* of the values
        import re
        codes = re.findall(r"\[[A-Z-]+\]", str(exc))
        brut = os.environ["GMAIL_MOT_DE_PASSE"]
        print(f"Gmail : connexion refusée ({type(exc).__name__} {' '.join(codes) or 'sans code'})")
        print(f"  adresse : domaine {adresse.rsplit('@', 1)[-1] if '@' in adresse else 'ABSENT (pas de @)'}, "
              f"espaces/retours : {adresse != os.environ['GMAIL_ADRESSE']}")
        print(f"  mot de passe : {len(mdp)} caractères après retrait des espaces "
              f"(16 attendus), lettres minuscules seulement : {mdp.isalpha() and mdp.islower()}, "
              f"retour à la ligne : {chr(10) in brut}")
        return
    print("Gmail : connexion OK")
    m.select("INBOX", readonly=True)
    _, data = m.search(None, "ALL")
    ids = data[0].split()
    print(f"Gmail : {len(ids)} messages dans la boîte")
    par_domaine = defaultdict(list)
    for i in ids[-300:]:
        _, h = m.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM)])")
        expediteur = email.utils.parseaddr(email.message_from_bytes(h[0][1]).get("From", ""))[1]
        par_domaine[expediteur.rsplit("@", 1)[-1].lower()].append(i)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for dom, lst in sorted(par_domaine.items()):
            for n, i in enumerate(lst[-5:]):
                _, raw = m.fetch(i, "(BODY.PEEK[])")
                b = raw[0][1]
                info = tarfile.TarInfo(f"{dom}/{n}.eml")
                info.size = len(b)
                tar.addfile(info, io.BytesIO(b))
    m.logout()
    # no sender names in the public log (the portals would give the cities away): counts only
    print(f"  {len(par_domaine)} expéditeurs différents (détail dans l'archive chiffrée)")
    Path("diagnostic").mkdir(exist_ok=True)
    Path("diagnostic/courriels.tar.chiffre").write_bytes(coffre.chiffrer(buf.getvalue(), coffre.cle()))
    print("Gmail : échantillons chiffrés")


def anthropic_() -> None:
    try:
        import anthropic
        r = anthropic.Anthropic().messages.create(
            model="claude-haiku-5-5", max_tokens=5,
            messages=[{"role": "user", "content": "Réponds juste: ok"}])
        print(f"Anthropic : OK (modèle {r.model})")
    except Exception as exc:
        print(f"Anthropic : échec ({type(exc).__name__})")


if __name__ == "__main__":
    gmail()
    anthropic_()
