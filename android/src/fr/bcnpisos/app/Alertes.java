package fr.bcnpisos.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * The notifications: reads `nouveautes.json.chiffre` (listings new or repriced in the last days)
 * and announces the new ones that pass the city's filters (chosen in the page, "Notifications").
 * Same rules as bcn_pisos/notifications.py (matches, describe, collect), which the PC's server used.
 */
final class Alertes {
    private Alertes() {}

    static final String FICHIER = "nouveautes.json.chiffre";
    static final String CH_ANNONCES = "annonces", CH_PRIX = "prix", CH_RECHERCHE = "recherche";

    // ------------------------------------------------------------------ JSON helpers
    static String str(JSONObject o, String k) {
        if (o == null) return "";
        Object v = o.opt(k);
        return v == null || v == JSONObject.NULL ? "" : String.valueOf(v);
    }

    /** A listing's number (price, size...), null if absent. */
    static Double val(JSONObject o, String k) {
        if (o == null) return null;
        Object v = o.opt(k);
        if (v instanceof Number) return ((Number) v).doubleValue();
        if (v instanceof String) {
            try {
                return Double.parseDouble((String) v);
            } catch (NumberFormatException e) {
                return null;
            }
        }
        return null;
    }

    /** A filter's number: empty, 0 and "0" mean "no limit" (num() in notifications.py). */
    static Double num(JSONObject f, String k) {
        Double d = val(f, k);
        return d == null || d == 0 ? null : d;
    }

    static boolean vrai(Object v) {
        if (v == null || v == JSONObject.NULL) return false;
        if (v instanceof Boolean) return (Boolean) v;
        if (v instanceof Number) return ((Number) v).doubleValue() != 0;
        if (v instanceof String) return !((String) v).isEmpty();
        if (v instanceof JSONArray) return ((JSONArray) v).length() > 0;
        if (v instanceof JSONObject) return ((JSONObject) v).length() > 0;
        return true;
    }

    static List<String> liste(JSONArray a) {
        List<String> out = new ArrayList<>();
        if (a != null) for (int i = 0; i < a.length(); i++) {
            Object v = a.opt(i);
            if (v != null && v != JSONObject.NULL) out.add(String.valueOf(v));
        }
        return out;
    }

    // ------------------------------------------------------------------ the page's filters
    static Double trajet(JSONObject g, String mode) {
        JSONObject it = g.optJSONObject("itineraire");
        JSONObject m = it == null ? null : it.optJSONObject("velo".equals(mode) ? "velo" : "tc");
        Double min = val(m, "minutes");
        if (min != null) return min;
        return "velo".equals(mode) ? null : val(g, "trajet_min");
    }

    static JSONObject marche(JSONObject g, List<String> lignes) {
        if (lignes.isEmpty()) return g.optJSONObject("transport");
        JSONObject best = null, par = g.optJSONObject("par_ligne");
        for (String lid : lignes) {
            JSONObject s = par == null ? null : par.optJSONObject(lid);
            if (s == null) continue;
            if (best == null || s.optDouble("metres", 1e9) < best.optDouble("metres", 1e9)) best = s;
        }
        return best;
    }

    /** Does a listing pass the filters saved from the page? (notifications.matches) */
    static boolean passe(JSONObject g, JSONObject f) {
        if (f == null) return true;
        Double price = val(g, "price"), size = val(g, "size"), rooms = val(g, "rooms");
        List<String> sites = liste(f.optJSONArray("sites"));
        if (!sites.isEmpty()) {
            boolean un = sites.contains(str(g, "source"));
            JSONArray aussi = g.optJSONArray("also");
            if (aussi != null) for (int i = 0; i < aussi.length(); i++)
                un |= sites.contains(str(aussi.optJSONObject(i), "source"));
            if (!un) return false;
        }
        Double pmin = num(f, "prix_min"), pmax = num(f, "prix_max");
        if (pmin != null && price != null && price < pmin) return false;
        if (pmax != null && price != null && price > pmax) return false;
        String t = str(f, "type");
        if (!t.isEmpty() && !"all".equals(t) && rooms != null) {
            int n;
            try {
                String x = t.replaceFirst("^r+", "");
                n = x.isEmpty() ? 0 : Integer.parseInt(x);
            } catch (NumberFormatException e) {
                n = 0;
            }
            Double tm = num(f, "type_max");
            boolean plus = f.optBoolean("plus", true) || n >= (tm == null ? 99 : tm.intValue());
            if (plus && rooms < n) return false;
            if (!plus && rooms != n) return false;
        }
        String m = str(f, "meuble");
        if (!m.isEmpty() && !"all".equals(m) && !m.equals(str(g, "meuble"))
                && !(f.optBoolean("meuble_inconnu", true) && str(g, "meuble").isEmpty())) return false;
        List<String> lignes = liste(f.optJSONArray("lignes"));
        JSONObject w = marche(g, lignes);
        if (!lignes.isEmpty() && w == null) return false;
        Double mm = num(f, "marche_max"), wm = val(w, "minutes");
        if (mm != null && wm != null && wm > mm) return false;
        String mode = str(f, "trajet_mode");
        Double tmax = num(f, "trajet_max"), tr = trajet(g, mode.isEmpty() ? "tc" : mode);
        if (tmax != null && tr != null && tr > tmax) return false;
        Double smin = num(f, "surface_min");
        if (smin != null && size != null && size < smin) return false;
        List<String> q = liste(f.optJSONArray("quartiers"));
        if (!q.isEmpty() && !q.contains(str(g, "district"))) return false;
        JSONObject v = g.optJSONObject("ia");
        Double scoreMin = num(f, "score_min"), score = val(v, "score");
        if (scoreMin != null && !(score != null && score >= scoreMin)) return false;
        if (vrai(f.opt("sans_alerte")) && v != null && vrai(v.opt("alertes"))) return false;
        if (vrai(f.opt("sans_court_terme")) && vrai(g.opt("court_terme"))) return false;
        Set<String> feats = new HashSet<>(liste(g.optJSONArray("features")));
        for (String x : liste(f.optJSONArray("equipements"))) if (!feats.contains(x)) return false;
        return true;
    }

    /** The filters in a few words, for the page (notifications.describe). */
    static String resume(JSONObject f, JSONObject reglages) {
        int noteMin = reglages == null ? 60 : reglages.optInt("note_min", 60);
        if (f == null || f.length() == 0) return noteMin > 0 ? "toutes les nouvelles annonces notées au moins " + noteMin + "/100 par l'IA"
                : "toutes les nouvelles annonces";
        List<String> b = new ArrayList<>();
        String t = str(f, "type");
        if (!t.isEmpty() && !"all".equals(t)) {
            int n = 0;
            try {
                String x = t.replaceFirst("^r+", "");
                n = x.isEmpty() ? 0 : Integer.parseInt(x);
            } catch (NumberFormatException ignored) {
            }
            b.add((n == 0 ? "studio" : "T" + (n + 1)) + (f.optBoolean("plus", true) ? " et +" : ""));
        }
        if (vrai(f.opt("prix_min")) || vrai(f.opt("prix_max")))
            b.add((vrai(f.opt("prix_min")) ? str(f, "prix_min") : "0") + "–"
                    + (vrai(f.opt("prix_max")) ? str(f, "prix_max") : "…") + " €");
        String m = str(f, "meuble");
        if (!m.isEmpty() && !"all".equals(m)) b.add(m);
        if (vrai(f.opt("surface_min"))) b.add("≥ " + str(f, "surface_min") + " m²");
        if (vrai(f.opt("trajet_max")))
            b.add("trajet ≤ " + str(f, "trajet_max") + " min" + ("velo".equals(str(f, "trajet_mode")) ? " à vélo" : ""));
        if (vrai(f.opt("marche_max"))) b.add("arrêt ≤ " + str(f, "marche_max") + " min à pied");
        List<String> l = liste(f.optJSONArray("lignes"));
        if (!l.isEmpty()) b.add(l.size() + " ligne(s)");
        List<String> q = liste(f.optJSONArray("quartiers"));
        if (!q.isEmpty()) b.add(String.join(", ", q.subList(0, Math.min(3, q.size()))) + (q.size() > 3 ? "…" : ""));
        if (vrai(f.opt("score_min"))) b.add("IA ≥ " + str(f, "score_min"));
        if (vrai(f.opt("sans_court_terme"))) b.add("sans court terme");
        if (vrai(f.opt("sans_alerte"))) b.add("sans alerte IA");
        List<String> e = liste(f.optJSONArray("equipements"));
        if (!e.isEmpty()) b.add(String.join(", ", e));
        return b.isEmpty() ? "toutes les nouvelles annonces" : String.join(" · ", b);
    }

    // ------------------------------------------------------------------ texts
    static String euros(Double p) {
        if (p == null || p == 0) return "prix ?";
        return String.format(Locale.FRANCE, "%,.0f €", p).replace('\u202f', ' ').replace('\u00a0', ' ');
    }

    static String court(JSONObject g, String ville) {
        List<String> b = new ArrayList<>();
        b.add(euros(val(g, "price")));
        Double s = val(g, "size");
        if (s != null) b.add(Math.round(s) + " m²");
        if (!str(g, "district").isEmpty()) b.add(str(g, "district"));
        return ville + " · " + String.join(" · ", b);
    }

    private static final String[][] MODES = {{"metro", "métro"}, {"tram", "tram"}, {"train", "train"},
            {"funiculaire", "funiculaire"}, {"bus", "bus"}, {"velo", "vélo"}};

    static String trajetTexte(JSONObject g) {
        List<String> parts = new ArrayList<>();
        JSONObject it = g.optJSONObject("itineraire");
        JSONObject tc = it == null ? null : it.optJSONObject("tc"), velo = it == null ? null : it.optJSONObject("velo");
        if (tc != null && val(tc, "minutes") != null)
            parts.add(Math.round(val(tc, "minutes")) + " min en transports"
                    + (str(tc, "trajet").isEmpty() ? "" : " (" + str(tc, "trajet") + ")"));
        if (velo != null && val(velo, "minutes") != null) parts.add(Math.round(val(velo, "minutes")) + " min à vélo");
        JSONObject t = g.optJSONObject("transport");
        if (parts.isEmpty() && t != null && val(t, "minutes") != null) {
            String mode = str(t, "mode");
            for (String[] x : MODES) if (x[0].equals(mode)) mode = x[1];
            List<String> refs = new ArrayList<>();
            for (String lid : liste(t.optJSONArray("lignes"))) refs.add(lid.substring(lid.indexOf(':') + 1));
            parts.add(Math.round(val(t, "minutes")) + " min à pied de " + str(t, "arret") + " (" + mode
                    + (refs.isEmpty() ? "" : " " + String.join(", ", refs)) + ")");
        }
        return String.join(" · ", parts);
    }

    static Set<String> urls(JSONObject g) {
        Set<String> s = new HashSet<>();
        if (!str(g, "url").isEmpty()) s.add(str(g, "url"));
        JSONArray a = g.optJSONArray("also");
        if (a != null) for (int i = 0; i < a.length(); i++) {
            String u = str(a.optJSONObject(i), "url");
            if (!u.isEmpty()) s.add(u);
        }
        return s;
    }

    static String iso(LocalDateTime t) {
        return t.truncatedTo(ChronoUnit.SECONDS).format(DateTimeFormatter.ISO_LOCAL_DATE_TIME);
    }

    // ------------------------------------------------------------------ the check
    /** What one check found, for the app's menu. */
    static final class Bilan {
        int nouvelles, annoncees, baisses;
        boolean premiere, inchange;
        String genere = "";

        @Override
        public String toString() {
            if (inchange) return "Rien de neuf depuis la dernière vérification.";
            if (premiere) return "Alertes prêtes : elles commencent avec les prochaines annonces.";
            return nouvelles + " nouvelle(s) annonce(s), " + annoncees + " notifiée(s)"
                    + (baisses > 0 ? ", " + baisses + " baisse(s) de prix" : "") + ".";
        }
    }

    /**
     * Downloads the recent listings (if changed) and announces what is new. `force`: handles the
     * file again even if unchanged (nothing is announced twice: the seen listings are remembered).
     */
    static synchronized Bilan verifier(Context c, boolean force) throws Exception {
        Prefs p = new Prefs(c);
        byte[] k = p.cle();
        if (k == null) throw new IllegalStateException("clé de déchiffrement absente");
        String txt = Donnees.actualiser(c, p, k, FICHIER);
        Bilan bilan = new Bilan();
        if (txt == null) {
            if (!force) {
                bilan.inchange = true;
                finLancement(c, p, null, bilan);
                return bilan;
            }
            txt = Donnees.lire(c, k, FICHIER);
            if (txt == null) throw new IllegalStateException("aucune donnée");
        }
        traiter(c, p, new JSONObject(txt), bilan);
        return bilan;
    }

    static void traiter(Context c, Prefs p, JSONObject d, Bilan bilan) {
        String genere = str(d, "genere");
        bilan.genere = genere;
        boolean premiere = p.debut().isEmpty();
        String avant = p.dernier();
        Set<String> vues = p.vues(), baisses = p.baisses();
        JSONArray rs = d.optJSONArray("recherches");
        for (int i = 0; rs != null && i < rs.length(); i++) {
            JSONObject r = rs.optJSONObject(i);
            String id = str(r, "id"), ville = str(r, "nom");
            JSONObject reg = r.optJSONObject("reglages");
            if (reg == null) reg = new JSONObject();
            boolean actif = reg.optBoolean("actif", true) && p.alertes();
            JSONObject f = p.filtres(id);
            boolean muet = !actif || (f != null && !f.optBoolean("actif", true));
            if (f != null && !f.optBoolean("actif", true)) f = null;
            boolean baissesOn = f != null ? f.optBoolean("baisses_prix", reg.optBoolean("baisses_prix", true))
                    : reg.optBoolean("baisses_prix", true);
            int noteMin = reg.optInt("note_min", 60);
            boolean ia = r.optBoolean("ia_actif", false);
            String vieux = iso(LocalDateTime.now().minusHours((long) (24 * reg.optDouble("attente_ia_jours", 2))));
            JSONArray as = r.optJSONArray("annonces");
            for (int j = 0; as != null && j < as.length(); j++) {
                JSONObject g = as.optJSONObject(j);
                if (g == null) continue;
                Set<String> u = urls(g);
                boolean dejaVue = false;
                for (String x : u) dejaVue |= vues.contains(x);
                String vue = str(g, "first_seen");
                if (!premiere && !u.isEmpty() && !dejaVue && vue.compareTo(p.debut()) > 0) {
                    JSONObject v = g.optJSONObject("ia");
                    Double score = val(v, "score");
                    if (score == null && ia && vue.compareTo(vieux) > 0) continue;   // not scored yet: next time
                    bilan.nouvelles++;
                    vues.addAll(u);
                    boolean voulue = f != null ? passe(g, f) : (score == null || score >= noteMin);
                    if (voulue && !muet) {
                        bilan.annoncees++;
                        String texte = trajetTexte(g);
                        String res = v != null && !str(v, "resume").isEmpty() ? str(v, "resume") : str(g, "title");
                        if (res.length() > 300) res = res.substring(0, 300);
                        texte = texte.isEmpty() ? res : res.isEmpty() ? texte : texte + " — " + res;
                        notifier(c, CH_ANNONCES, ("a" + str(g, "url")).hashCode(),
                                "Nouvelle annonce" + (score != null ? " · IA " + Math.round(score) + "/100" : ""),
                                court(g, ville), texte, str(g, "url"), str(g, "image"), id);
                    }
                } else {
                    vues.addAll(u);
                }
                // price drop since the last file handled
                JSONArray h = g.optJSONArray("price_history");
                if (premiere || !baissesOn || muet || h == null || h.length() < 2) continue;
                JSONObject der = h.optJSONObject(h.length() - 1), prec = h.optJSONObject(h.length() - 2);
                Double nouveau = val(der, "price"), ancien = val(prec, "price");
                if (nouveau == null || ancien == null || nouveau >= ancien) continue;
                if (str(der, "date").compareTo(avant) <= 0) continue;
                String cle = str(g, "url") + "|" + Math.round(nouveau);
                if (baisses.contains(cle) || !passe(g, f)) continue;
                baisses.add(cle);
                bilan.baisses++;
                notifier(c, CH_PRIX, ("p" + cle).hashCode(),
                        "Baisse de prix : " + euros(ancien) + " → " + euros(nouveau), court(g, ville),
                        String.join(" — ", nonVides(trajetTexte(g), str(g, "title"))), str(g, "url"), str(g, "image"), id);
            }
        }
        p.setVues(vues);
        p.setBaisses(baisses);
        if (premiere) {
            p.setDebut(genere);
            bilan.premiere = true;
        }
        if (!genere.isEmpty()) p.setDernier(genere);
        finLancement(c, p, genere, bilan);
    }

    private static List<String> nonVides(String... s) {
        List<String> out = new ArrayList<>();
        for (String x : s) if (x != null && !x.isEmpty()) out.add(x);
        return out;
    }

    /** A search started from the phone: one summary once its data is here (or give up after 40 min). */
    private static void finLancement(Context c, Prefs p, String genere, Bilan b) {
        long t = p.lancement();
        if (t == 0) return;
        String depuis = iso(LocalDateTime.ofInstant(Instant.ofEpochMilli(t), ZoneId.systemDefault()));
        if (genere != null && genere.compareTo(depuis) > 0) {
            p.setLancement(0);
            notifier(c, CH_RECHERCHE, 7, "Recherche terminée",
                    b.nouvelles + " nouvelle(s) annonce(s), dont " + b.annoncees + " notifiée(s)"
                            + (b.baisses > 0 ? " · " + b.baisses + " baisse(s) de prix" : ""), "", null, null, null);
        } else if (System.currentTimeMillis() - t > 40 * 60_000L) {
            p.setLancement(0);
        }
    }

    // ------------------------------------------------------------------ notifications
    static void canaux(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        NotificationChannel a = new NotificationChannel(CH_ANNONCES, "Nouvelles annonces",
                NotificationManager.IMPORTANCE_HIGH);
        NotificationChannel p = new NotificationChannel(CH_PRIX, "Baisses de prix",
                NotificationManager.IMPORTANCE_HIGH);
        NotificationChannel r = new NotificationChannel(CH_RECHERCHE, "Recherches lancées du téléphone",
                NotificationManager.IMPORTANCE_DEFAULT);
        nm.createNotificationChannels(Arrays.asList(a, p, r));
        nm.deleteNotificationChannel("service");   // the old app's permanent connection, gone
    }

    static void notifier(Context c, String canal, int nid, String titre, String sous, String texte, String url,
                         String image, String ville) {
        if (Build.VERSION.SDK_INT >= 33
                && c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            return;
        canaux(c);
        Intent board = new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (ville != null) board.putExtra("ville", ville);
        PendingIntent boardPi = PendingIntent.getActivity(c, nid * 2, board,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        PendingIntent open = boardPi;
        boolean lien = url != null && url.startsWith("https://");
        if (lien) {
            Intent view = new Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            open = PendingIntent.getActivity(c, nid * 2 + 1, view,
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        }
        String big = sous == null || sous.isEmpty() ? texte : texte == null || texte.isEmpty() ? sous : sous + "\n" + texte;
        Notification.Builder b = new Notification.Builder(c, canal)
                .setSmallIcon(R.drawable.ic_stat)
                .setColor(c.getColor(R.color.brand))
                .setContentTitle(titre)
                .setContentText(sous == null || sous.isEmpty() ? texte : sous)
                .setStyle(new Notification.BigTextStyle().bigText(big))
                .setContentIntent(open)
                .setAutoCancel(true)
                .setWhen(System.currentTimeMillis())
                .setShowWhen(true);
        if (lien) {
            b.addAction(new Notification.Action.Builder(null, "Voir l'annonce", open).build());
            b.addAction(new Notification.Action.Builder(null, "Tableau de bord", boardPi).build());
            Bitmap img = Api.image(image);
            if (img != null) b.setLargeIcon(img).setStyle(new Notification.BigPictureStyle().bigPicture(img)
                    .setSummaryText(sous));
        }
        c.getSystemService(NotificationManager.class).notify(nid, b.build());
    }
}
