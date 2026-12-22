package com.lanshare.app;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Tiny HTTP client for the lan-share server.
 * Tries the built-in LAN addresses in order and remembers the one that answers.
 */
public class Api {
    public static final String[] SERVERS = {"192.168.1.88:8090", "10.91.66.88:8090"};

    private String base; // e.g. "192.168.1.88:8090"

    public String base() {
        return base;
    }

    public interface Progress {
        void onProgress(long done, long total);
    }

    private static String[] order(String base) {
        if (base == null) return SERVERS;
        if (base.equals(SERVERS[0])) return new String[]{SERVERS[0], SERVERS[1]};
        return new String[]{SERVERS[1], SERVERS[0]};
    }

    private HttpURLConnection open(String host, String method, String path) throws IOException {
        URL url = new URL("http://" + host + path);
        HttpURLConnection c = (HttpURLConnection) url.openConnection();
        c.setRequestMethod(method);
        c.setConnectTimeout(2500);
        c.setReadTimeout(30000);
        c.setUseCaches(false);
        return c;
    }

    private static String readAll(InputStream in) throws IOException {
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
        return new String(bos.toByteArray(), StandardCharsets.UTF_8);
    }

    private String request(String method, String path, String jsonBody) throws Exception {
        Exception last = null;
        for (String host : order(base)) {
            HttpURLConnection c = null;
            try {
                c = open(host, method, path);
                if (jsonBody != null) {
                    c.setDoOutput(true);
                    c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    byte[] b = jsonBody.getBytes(StandardCharsets.UTF_8);
                    c.setFixedLengthStreamingMode(b.length);
                    try (OutputStream os = c.getOutputStream()) {
                        os.write(b);
                    }
                }
                int code = c.getResponseCode();
                InputStream is = code >= 400 ? c.getErrorStream() : c.getInputStream();
                String body = is == null ? "" : readAll(is);
                if (code >= 400) throw new IOException("HTTP " + code + ": " + body);
                base = host;
                return body;
            } catch (Exception e) {
                last = e;
            } finally {
                if (c != null) c.disconnect();
            }
        }
        throw last != null ? last : new IOException("no server");
    }

    public boolean health() {
        try {
            JSONObject o = new JSONObject(request("GET", "/api/health", null));
            return o.optBoolean("ok");
        } catch (Exception e) {
            return false;
        }
    }

    public JSONArray list() throws Exception {
        JSONObject o = new JSONObject(request("GET", "/api/items?limit=200", null));
        return o.getJSONArray("items");
    }

    /** GET /api/version -> {ok, windows:{...}, android:{version,versionCode,...}} */
    public JSONObject version() throws Exception {
        return new JSONObject(request("GET", "/api/version", null));
    }

    /** Stream an arbitrary server path (e.g. /download/android) into out. */
    public void downloadUrl(String path, OutputStream out, Progress p) throws Exception {
        Exception last = null;
        for (String host : order(base)) {
            HttpURLConnection c = null;
            try {
                c = open(host, "GET", path);
                int code = c.getResponseCode();
                if (code >= 400) throw new IOException("HTTP " + code);
                long total = c.getContentLengthLong();
                byte[] buf = new byte[64 * 1024];
                long done = 0;
                try (InputStream in = c.getInputStream()) {
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                        done += n;
                        if (p != null) p.onProgress(done, total);
                    }
                }
                base = host;
                return;
            } catch (Exception e) {
                last = e;
            } finally {
                if (c != null) c.disconnect();
            }
        }
        throw last != null ? last : new IOException("download failed");
    }

    public void delete(String id) throws Exception {
        request("DELETE", "/api/items/" + id, null);
    }

    public void addText(String text, String title) throws Exception {
        JSONObject b = new JSONObject();
        b.put("text", text);
        b.put("title", title);
        b.put("src", "android");
        request("POST", "/api/text", b.toString());
    }

    /** Chunked upload (1 MiB chunks) so a locked screen or dropped Wi-Fi does not lose the file. */
    public void upload(InputStream in, String name, long size, String mime, Progress p) throws Exception {
        JSONObject begin = new JSONObject();
        begin.put("name", name);
        begin.put("size", size);
        begin.put("mime", mime);
        begin.put("src", "android");
        JSONObject resp = new JSONObject(request("POST", "/api/uploads", begin.toString()));
        String id = resp.getString("id");
        final int CHUNK = 1024 * 1024;

        long offset = 0;
        byte[] buf = new byte[CHUNK];
        while (true) {
            int filled = 0;
            while (filled < CHUNK) {
                int n = in.read(buf, filled, CHUNK - filled);
                if (n < 0) break;
                filled += n;
            }
            if (filled == 0) break;
            putChunkWithRetry(id, offset, buf, filled);
            offset += filled;
            if (p != null) p.onProgress(offset, size);
            if (filled < CHUNK) break;
        }
        request("POST", "/api/uploads/" + id + "/complete", null);
    }

    private void putChunkWithRetry(String id, long offset, byte[] buf, int len) throws Exception {
        Exception last = null;
        for (int attempt = 0; attempt < 3; attempt++) {
            HttpURLConnection c = null;
            try {
                String host = base != null ? base : SERVERS[0];
                c = open(host, "PUT", "/api/uploads/" + id + "?offset=" + offset);
                c.setDoOutput(true);
                c.setFixedLengthStreamingMode(len);
                c.setRequestProperty("Content-Type", "application/octet-stream");
                try (OutputStream os = c.getOutputStream()) {
                    os.write(buf, 0, len);
                }
                int code = c.getResponseCode();
                String body = "";
                InputStream is = code >= 400 ? c.getErrorStream() : c.getInputStream();
                if (is != null) body = readAll(is);
                if (code >= 400) throw new IOException("HTTP " + code + ": " + body);
                return;
            } catch (Exception e) {
                last = e;
                try {
                    Thread.sleep(500L * (attempt + 1));
                } catch (InterruptedException ie) {
                    Thread.currentThread().interrupt();
                    throw ie;
                }
            } finally {
                if (c != null) c.disconnect();
            }
        }
        throw last != null ? last : new IOException("chunk failed");
    }

    public void download(String id, OutputStream out, Progress p) throws Exception {
        Exception last = null;
        for (String host : order(base)) {
            HttpURLConnection c = null;
            try {
                c = open(host, "GET", "/api/items/" + id + "/download");
                int code = c.getResponseCode();
                if (code >= 400) throw new IOException("HTTP " + code);
                long total = c.getContentLengthLong();
                byte[] buf = new byte[64 * 1024];
                long done = 0;
                try (InputStream in = c.getInputStream()) {
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                        done += n;
                        if (p != null) p.onProgress(done, total);
                    }
                }
                base = host;
                return;
            } catch (Exception e) {
                last = e;
            } finally {
                if (c != null) c.disconnect();
            }
        }
        throw last != null ? last : new IOException("download failed");
    }
}
