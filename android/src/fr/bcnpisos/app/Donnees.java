package fr.bcnpisos.app;

import android.content.Context;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.file.Files;

/**
 * The encrypted files of the `donnees` branch, kept as downloaded (still encrypted) in the app's
 * private folder: decrypted in memory only, when needed.
 */
final class Donnees {
    private Donnees() {}

    /**
     * Downloads `nom` if it changed on GitHub. Returns its decrypted content when a new version was
     * stored, null when unchanged. A file that does not decrypt with the key is refused (the
     * previous one is kept).
     */
    static String actualiser(Context c, Prefs p, byte[] k, String nom) throws Exception {
        File f = new File(c.getFilesDir(), nom);
        Api.Fichier r = Api.fichier(p.depot(), p.jeton(), nom, f.exists() ? p.etag(nom) : "");
        if (r.code == 304) return null;
        String txt;
        try {
            txt = Coffre.ouvrir(r.corps, k);
        } catch (java.security.GeneralSecurityException e) {
            throw new IllegalStateException("les données ne se déchiffrent pas : la clé saisie n'est pas la bonne");
        }
        synchronized (Donnees.class) {
            File tmp = new File(c.getFilesDir(), nom + ".tmp");
            try (FileOutputStream o = new FileOutputStream(tmp)) {
                o.write(r.corps);
                o.getFD().sync();
            }
            if (!tmp.renameTo(f)) throw new IOException("écriture impossible");
        }
        p.setEtag(nom, r.etag);
        return txt;
    }

    /** The stored version, decrypted; null if none. */
    static String lire(Context c, byte[] k, String nom) throws Exception {
        File f = new File(c.getFilesDir(), nom);
        if (!f.exists()) return null;
        byte[] b;
        synchronized (Donnees.class) {
            b = Files.readAllBytes(f.toPath());
        }
        return Coffre.ouvrir(b, k);
    }

    static boolean present(Context c, String nom) {
        return new File(c.getFilesDir(), nom).exists();
    }

    /** Forgets one stored file (unreadable): the next download fetches it again in full. */
    static void oublier(Context c, Prefs p, String nom) {
        synchronized (Donnees.class) {
            new File(c.getFilesDir(), nom).delete();
        }
        p.setEtag(nom, "");
    }

    /** Forgets everything downloaded (new key or new repository). */
    static void effacer(Context c, Prefs p) {
        for (String nom : new String[]{"appli.json.chiffre", Alertes.FICHIER, "lignes.json.chiffre"}) {
            new File(c.getFilesDir(), nom).delete();
            p.setEtag(nom, "");
        }
    }
}
