package fr.bcnpisos.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.LinkedHashSet;
import java.util.Set;

/**
 * The app's settings and memory. The decryption key and the GitHub token are stored encrypted
 * by a key of the Android Keystore (Coffre.proteger): never in clear on the phone.
 */
final class Prefs {
    static final String DEPOT_DEFAUT = "NicoSalas34/bcn-pisos-v2";

    private final Context c;
    private final SharedPreferences p;

    Prefs(Context c) {
        this.c = c.getApplicationContext();
        p = this.c.getSharedPreferences("bcn2", Context.MODE_PRIVATE);
    }

    // ------------------------------------------------------------ secrets
    /** The 32-byte key of the data, or null if not entered (or unreadable). */
    byte[] cle() {
        String s = secret("cle");
        try {
            return s.isEmpty() ? null : Coffre.cle(s);
        } catch (Exception e) {
            return null;
        }
    }

    void setCle(String base64) throws Exception {
        Coffre.cle(base64);   // checks it
        p.edit().putString("cle", Coffre.proteger(base64.trim())).commit();
    }

    /** Optional fine-grained GitHub token: reads a private repository, starts a search. */
    String jeton() { return secret("jeton"); }

    void setJeton(String t) throws Exception {
        t = t == null ? "" : t.trim();
        p.edit().putString("jeton", t.isEmpty() ? "" : Coffre.proteger(t)).commit();
    }

    private String secret(String k) {
        String v = p.getString(k, "");
        if (v.isEmpty()) return "";
        try {
            return Coffre.devoiler(v);
        } catch (Exception e) {
            return "";
        }
    }

    // ------------------------------------------------------------ settings
    String depot() { return p.getString("depot", DEPOT_DEFAUT); }
    void setDepot(String s) { p.edit().putString("depot", s.trim()).apply(); }

    String ville() { return p.getString("ville", ""); }
    void setVille(String s) { p.edit().putString("ville", s).apply(); }

    boolean alertes() { return p.getBoolean("alertes", true); }
    void setAlertes(boolean v) { p.edit().putBoolean("alertes", v).apply(); }

    String etag(String fichier) { return p.getString("etag_" + fichier, ""); }
    void setEtag(String fichier, String v) { p.edit().putString("etag_" + fichier, v == null ? "" : v).commit(); }

    // ------------------------------------------- what the page saves (was on the PC's server)
    /** Notification filters of a city, chosen in the page; null = the default rule. */
    JSONObject filtres(String ville) {
        JSONObject f = json(p.getString("filtres_" + ville, ""));
        return f == null || f.length() == 0 ? null : f;    // {} = no filter (as notifications.py)
    }

    void setFiltres(String ville, JSONObject f) {
        p.edit().putString("filtres_" + ville, f == null ? "" : f.toString()).putBoolean("filtres_faits_" + ville, true)
                .apply();
    }

    boolean filtresFaits(String ville) { return p.getBoolean("filtres_faits_" + ville, false); }

    /** Favourites and hidden listings of a city: {favs: [...], hidden: [...], maj}. */
    JSONObject perso(String ville) {
        return json(p.getString("perso_" + ville, ""));
    }

    void setPerso(String ville, JSONObject o) {
        p.edit().putString("perso_" + ville, o == null ? "" : o.toString()).apply();
    }

    private static JSONObject json(String s) {
        if (s == null || s.isEmpty()) return null;
        try {
            return new JSONObject(s);
        } catch (Exception e) {
            return null;
        }
    }

    // ------------------------------------------------------------ notifications' memory
    /** Generation date of the first data read: listings first seen before are not "new". */
    String debut() { return p.getString("debut", ""); }
    void setDebut(String s) { p.edit().putString("debut", s).apply(); }

    /** Generation date of the last "nouveautes" file handled. */
    String dernier() { return p.getString("dernier", ""); }
    void setDernier(String s) { p.edit().putString("dernier", s).apply(); }

    Set<String> vues() { return set("vues"); }
    void setVues(Set<String> s) { putSet("vues", s, 6000); }

    Set<String> baisses() { return set("baisses"); }
    void setBaisses(Set<String> s) { putSet("baisses", s, 2000); }

    private Set<String> set(String k) {
        Set<String> out = new LinkedHashSet<>();
        try {
            JSONArray a = new JSONArray(p.getString(k, "[]"));
            for (int i = 0; i < a.length(); i++) out.add(a.getString(i));
        } catch (Exception ignored) {
        }
        return out;
    }

    /** Keeps the last `max` entries (insertion order). */
    private void putSet(String k, Set<String> s, int max) {
        JSONArray a = new JSONArray();
        int skip = Math.max(0, s.size() - max), i = 0;
        for (String x : s) if (i++ >= skip) a.put(x);
        p.edit().putString(k, a.toString()).commit();
    }

    /** When a search was asked from the phone (ms), 0 = none waiting. */
    long lancement() { return p.getLong("lancement", 0); }
    void setLancement(long t) { p.edit().putLong("lancement", t).apply(); }

    String erreurLancement() { return p.getString("erreur_lancement", ""); }
    void setErreurLancement(String s) { p.edit().putString("erreur_lancement", s == null ? "" : s).apply(); }

    boolean notifDemandee() { return p.getBoolean("notif_demandee", false); }
    void setNotifDemandee() { p.edit().putBoolean("notif_demandee", true).apply(); }
}
