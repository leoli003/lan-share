package com.lanshare.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** lan-share Android client: list / download / delete + upload (also as a system share target). */
public class MainActivity extends Activity {

    private final Api api = new Api();
    private final ExecutorService pool = Executors.newCachedThreadPool();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final List<JSONObject> items = new ArrayList<>();
    private final SimpleDateFormat timeFmt = new SimpleDateFormat("MM-dd HH:mm", Locale.getDefault());

    private ItemAdapter adapter;
    private TextView status;
    private boolean refreshing;
    private boolean uploading;
    private boolean resumed;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(buildUi());
        adapter = new ItemAdapter();
        ListView list = findViewById(android.R.id.list);
        list.setAdapter(adapter);
        // Row-level listeners are attached in the adapter (more reliable than
        // ListView.setOnItemClickListener on some OEM launchers).
        refresh();
        handleShare(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShare(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        if (!uploading) refresh();
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
    }

    // ------------------------------------------------------------ UI ------
    private View buildUi() {
        int pad = dp(10);
        final LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);
        // targetSdk 35+ draws edge-to-edge: keep content clear of status/navigation bars,
        // otherwise the system bars overlay (and swallow touches on) the first row.
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            int l, t, r, b;
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets sb = insets.getInsets(
                        android.view.WindowInsets.Type.systemBars()
                                | android.view.WindowInsets.Type.displayCutout());
                l = sb.left; t = sb.top; r = sb.right; b = sb.bottom;
            } else {
                l = insets.getSystemWindowInsetLeft();
                t = insets.getSystemWindowInsetTop();
                r = insets.getSystemWindowInsetRight();
                b = insets.getSystemWindowInsetBottom();
            }
            v.setPadding(pad + l, pad + t, pad + r, pad + b);
            return insets;
        });

        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setGravity(Gravity.CENTER_VERTICAL);
        status = new TextView(this);
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        status.setText("正在连接…");
        top.addView(status, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        Button update = new Button(this);
        update.setText("更新");
        update.setOnClickListener(v -> checkUpdate());
        top.addView(update);
        Button refresh = new Button(this);
        refresh.setText("刷新");
        refresh.setOnClickListener(v -> refresh());
        top.addView(refresh);
        root.addView(top);

        ListView list = new ListView(this);
        list.setId(android.R.id.list);
        list.setDividerHeight(1);
        root.addView(list, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout bottom = new LinearLayout(this);
        bottom.setOrientation(LinearLayout.HORIZONTAL);
        bottom.setPadding(0, pad, 0, 0);
        Button upload = new Button(this);
        upload.setText("上传文件");
        upload.setOnClickListener(v -> pickFiles());
        Button text = new Button(this);
        text.setText("新建文字");
        text.setOnClickListener(v -> newTextDialog());
        bottom.addView(upload, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        bottom.addView(text, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        root.addView(bottom);

        TextView hint = new TextView(this);
        hint.setText("点条目：下载 / 查看文字　长按：删除");
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        hint.setPadding(0, pad, 0, 0);
        root.addView(hint);

        return root;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density);
    }

    private void setStatus(String s) {
        status.setText(s);
    }

    // -------------------------------------------------------- list --------
    private void refresh() {
        if (refreshing) return;
        refreshing = true;
        pool.execute(() -> {
            try {
                JSONArray arr = api.list();
                List<JSONObject> fresh = new ArrayList<>();
                for (int i = 0; i < arr.length(); i++) fresh.add(arr.getJSONObject(i));
                ui.post(() -> {
                    items.clear();
                    items.addAll(fresh);
                    adapter.notifyDataSetChanged();
                    setStatus("已连接 " + api.base() + " · " + fresh.size() + " 条");
                    refreshing = false;
                });
            } catch (Exception e) {
                ui.post(() -> {
                    setStatus("未连接：" + msgOf(e));
                    refreshing = false;
                });
            }
        });
    }

    private void onItemTap(int position) {
        android.util.Log.d("LanShare", "onItemTap " + position);
        if (position < 0 || position >= items.size()) return;
        JSONObject it = items.get(position);
        if ("text".equals(it.optString("kind"))) {
            String text = it.optString("text");
            new AlertDialog.Builder(this)
                    .setTitle(it.optString("name"))
                    .setMessage(text)
                    .setPositiveButton("关闭", null)
                    .show();
        } else {
            confirmDownload(it);
        }
    }

    private void confirmDownload(JSONObject it) {
        new AlertDialog.Builder(this)
                .setTitle("下载")
                .setMessage(it.optString("name"))
                .setNegativeButton("取消", null)
                .setPositiveButton("下载", (d, w) -> download(it))
                .show();
    }

    private void download(JSONObject it) {
        final String id = it.optString("id");
        final String name = it.optString("name");
        final String mime = it.optString("mime", "application/octet-stream");
        setStatus("下载中 " + name + "…");
        pool.execute(() -> {
            try {
                String where;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentResolver cr = getContentResolver();
                    ContentValues cv = new ContentValues();
                    cv.put(MediaStore.Downloads.DISPLAY_NAME, name);
                    cv.put(MediaStore.Downloads.MIME_TYPE, mime);
                    cv.put(MediaStore.Downloads.IS_PENDING, 1);
                    Uri uri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                    if (uri == null) throw new IOException("无法创建下载文件");
                    try (OutputStream os = cr.openOutputStream(uri)) {
                        if (os == null) throw new IOException("无法写入下载文件");
                        api.download(id, os, null);
                    }
                    cv.clear();
                    cv.put(MediaStore.Downloads.IS_PENDING, 0);
                    cr.update(uri, cv, null, null);
                    where = "系统下载目录";
                } else {
                    File dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                    if (dir == null) dir = getFilesDir();
                    dir.mkdirs();
                    File f = new File(dir, name);
                    try (OutputStream os = new FileOutputStream(f)) {
                        api.download(id, os, null);
                    }
                    where = f.getAbsolutePath();
                }
                final String w = where;
                ui.post(() -> {
                    setStatus("已下载 " + name);
                    Toast.makeText(this, "已保存到 " + w, Toast.LENGTH_LONG).show();
                });
            } catch (Exception e) {
                ui.post(() -> {
                    setStatus("下载失败：" + msgOf(e));
                    Toast.makeText(this, "下载失败：" + msgOf(e), Toast.LENGTH_LONG).show();
                });
            }
        });
    }

    private void confirmDelete(int position) {
        if (position < 0 || position >= items.size()) return;
        JSONObject it = items.get(position);
        new AlertDialog.Builder(this)
                .setTitle("删除")
                .setMessage("确定删除「" + it.optString("name") + "」？\n删除后其他设备也将看不到。")
                .setNegativeButton("取消", null)
                .setPositiveButton("删除", (d, w) -> doDelete(it))
                .show();
    }

    private void doDelete(JSONObject it) {
        final String id = it.optString("id");
        pool.execute(() -> {
            try {
                api.delete(id);
                ui.post(() -> {
                    Toast.makeText(this, "已删除", Toast.LENGTH_SHORT).show();
                    refresh();
                });
            } catch (Exception e) {
                ui.post(() -> Toast.makeText(this, "删除失败：" + msgOf(e), Toast.LENGTH_LONG).show());
            }
        });
    }

    // ------------------------------------------------------- upload -------
    private void pickFiles() {
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        i.addCategory(Intent.CATEGORY_OPENABLE);
        i.setType("*/*");
        i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        startActivityForResult(i, 1001);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != 1001 || resultCode != RESULT_OK || data == null) return;
        List<Uri> uris = new ArrayList<>();
        if (data.getClipData() != null) {
            for (int i = 0; i < data.getClipData().getItemCount(); i++) {
                uris.add(data.getClipData().getItemAt(i).getUri());
            }
        } else if (data.getData() != null) {
            uris.add(data.getData());
        }
        if (!uris.isEmpty()) startUploads(uris);
    }

    /** Called when the app was started from another app's share sheet (WeChat / QQ / gallery...). */
    private void handleShare(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        if (Intent.ACTION_SEND.equals(action)) {
            Uri stream = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (stream != null) {
                List<Uri> one = new ArrayList<>();
                one.add(stream);
                startUploads(one);
                return;
            }
            CharSequence text = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
            if (text != null && text.length() > 0) postText(text.toString(), "");
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> streams = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (streams != null && !streams.isEmpty()) startUploads(streams);
        }
    }

    private void startUploads(List<Uri> uris) {
        if (uploading) {
            Toast.makeText(this, "正在上传，请稍候", Toast.LENGTH_SHORT).show();
            return;
        }
        uploading = true;
        setStatus("开始上传 " + uris.size() + " 个文件…");
        pool.execute(() -> {
            int ok = 0;
            List<String> failed = new ArrayList<>();
            for (int i = 0; i < uris.size(); i++) {
                Uri uri = uris.get(i);
                final int idx = i + 1;
                final int total = uris.size();
                String name = "shared_file";
                long size = -1;
                String mime = "application/octet-stream";
                try {
                    String[] meta = queryMeta(uri);
                    name = meta[0];
                    size = Long.parseLong(meta[1]);
                    mime = meta[2];
                    try (InputStream in = getContentResolver().openInputStream(uri)) {
                        if (in == null) throw new IOException("无法打开文件");
                        final String fname = name;
                        if (size > 0) {
                            api.upload(in, name, size, mime, (done, tot) -> {
                                long pct = tot > 0 ? done * 100 / tot : 0;
                                ui.post(() -> setStatus("上传中 [" + idx + "/" + total + "] " + fname + "  " + pct + "%"));
                            });
                        } else {
                            // size unknown: buffer to a temp file first
                            File tmp = new File(getCacheDir(), "upload.tmp");
                            try (FileOutputStream fos = new FileOutputStream(tmp)) {
                                byte[] buf = new byte[64 * 1024];
                                int n;
                                long tot = 0;
                                while ((n = in.read(buf)) > 0) {
                                    fos.write(buf, 0, n);
                                    tot += n;
                                }
                                size = tot;
                            }
                            try (InputStream fin = new java.io.FileInputStream(tmp)) {
                                api.upload(fin, name, size, mime, (done, tot) -> {
                                    long pct = tot > 0 ? done * 100 / tot : 0;
                                    ui.post(() -> setStatus("上传中 [" + idx + "/" + total + "] " + fname + "  " + pct + "%"));
                                });
                            }
                        }
                    }
                    ok++;
                } catch (Exception e) {
                    failed.add(name + "：" + msgOf(e));
                }
            }
            final int okF = ok;
            ui.post(() -> {
                uploading = false;
                String msg = "已上传 " + okF + " 个" + (failed.isEmpty() ? "" : "，失败 " + failed.size() + " 个");
                setStatus(msg);
                Toast.makeText(this, msg, Toast.LENGTH_LONG).show();
                if (!failed.isEmpty()) {
                    new AlertDialog.Builder(this)
                            .setTitle("上传失败")
                            .setMessage(String.join("\n", failed))
                            .setPositiveButton("好", null)
                            .show();
                }
                refresh();
            });
        });
    }

    private String[] queryMeta(Uri uri) {
        ContentResolver cr = getContentResolver();
        String name = null;
        long size = -1;
        try (Cursor c = cr.query(uri, new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE}, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int iName = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                int iSize = c.getColumnIndex(OpenableColumns.SIZE);
                if (iName >= 0 && !c.isNull(iName)) name = c.getString(iName);
                if (iSize >= 0 && !c.isNull(iSize)) size = c.getLong(iSize);
            }
        } catch (Exception ignored) {
        }
        if (name == null || name.isEmpty()) {
            name = "shared_" + System.currentTimeMillis();
        }
        String mime = cr.getType(uri);
        if (mime == null) mime = "application/octet-stream";
        return new String[]{name, String.valueOf(size), mime};
    }

    private void newTextDialog() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(16), dp(8), dp(16), dp(8));
        EditText title = new EditText(this);
        title.setHint("标题（可选）");
        EditText body = new EditText(this);
        body.setHint("内容");
        body.setMinLines(4);
        box.addView(title);
        box.addView(body);
        new AlertDialog.Builder(this)
                .setTitle("新建文字")
                .setView(box)
                .setNegativeButton("取消", null)
                .setPositiveButton("发送", (d, w) -> {
                    String t = body.getText().toString().trim();
                    if (!t.isEmpty()) postText(t, title.getText().toString().trim());
                })
                .show();
    }

    private void postText(String text, String title) {
        setStatus("正在发送文字…");
        pool.execute(() -> {
            try {
                api.addText(text, title);
                ui.post(() -> {
                    setStatus("已发送文字");
                    Toast.makeText(this, "已发送", Toast.LENGTH_SHORT).show();
                    refresh();
                });
            } catch (Exception e) {
                ui.post(() -> {
                    setStatus("发送失败：" + msgOf(e));
                    Toast.makeText(this, "发送失败：" + msgOf(e), Toast.LENGTH_LONG).show();
                });
            }
        });
    }

    // ------------------------------------------------------- update -------
    private void checkUpdate() {
        setStatus("正在检查更新…");
        pool.execute(() -> {
            try {
                JSONObject o = api.version();
                JSONObject a = o.optJSONObject("android");
                if (a == null) {
                    ui.post(() -> { setStatus("服务端未发布安卓版本"); toast("服务端未发布安卓版本"); });
                    return;
                }
                if (a.optInt("versionCode", 0) <= myVersionCode()) {
                    final String cur = myVersionName();
                    ui.post(() -> { setStatus("已是最新版本 " + cur); toast("已是最新版本 " + cur); });
                    return;
                }
                ui.post(() -> promptUpdate(a));
            } catch (Exception e) {
                final String m = msgOf(e);
                ui.post(() -> { setStatus("检查更新失败：" + m); toast("检查更新失败：" + m); });
            }
        });
    }

    private void promptUpdate(JSONObject a) {
        String ver = a.optString("version", "?");
        String notes = a.optString("notes", "").trim();
        String msg = "发现新版本 " + ver + "（当前 " + myVersionName() + "）。";
        if (!notes.isEmpty()) msg += "\n\n" + notes;
        msg += "\n\n现在下载并安装？";
        new AlertDialog.Builder(this)
                .setTitle("升级")
                .setMessage(msg)
                .setNegativeButton("取消", null)
                .setPositiveButton("升级", (d, w) -> downloadAndInstall(a))
                .show();
    }

    private void downloadAndInstall(JSONObject a) {
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            toast("请先允许本应用安装未知来源应用");
            try {
                startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName())));
            } catch (Exception e) {
                toast("无法打开设置：" + msgOf(e));
            }
            return;
        }
        final String path = a.optString("path", "/download/android");
        final String sha = a.optString("sha256", "");
        setStatus("正在下载新版本…");
        pool.execute(() -> {
            try {
                File apk = new File(getCacheDir(), "update.apk");
                try (OutputStream os = new FileOutputStream(apk)) {
                    api.downloadUrl(path, os, (done, total) -> {
                        long pct = total > 0 ? done * 100 / total : 0;
                        ui.post(() -> setStatus("下载新版本 " + pct + "%"));
                    });
                }
                if (!sha.isEmpty() && !sha.equalsIgnoreCase(sha256(apk))) {
                    //noinspection ResultOfMethodCallIgnored
                    apk.delete();
                    throw new IOException("安装包校验失败（sha256 不匹配）");
                }
                ui.post(() -> doInstall(apk));
            } catch (Exception e) {
                final String m = msgOf(e);
                ui.post(() -> { setStatus("下载失败：" + m); toast("下载失败：" + m); });
            }
        });
    }

    private void doInstall(File apk) {
        setStatus("正在启动安装…");
        try {
            // Serve the cached apk through our content provider, then hand it to
            // the system package installer UI (works on OEM skins that block the
            // silent PackageInstaller session path).
            Uri uri = Uri.parse("content://" + ApkProvider.AUTHORITY + "/" + apk.getName());
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(uri, "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
            setStatus("请在系统安装界面确认升级");
        } catch (Exception e) {
            setStatus("安装失败：" + msgOf(e));
            toast("安装失败：" + msgOf(e));
        }
    }

    private int myVersionCode() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            return (int) (Build.VERSION.SDK_INT >= 28 ? pi.getLongVersionCode() : pi.versionCode);
        } catch (Exception e) {
            return 0;
        }
    }

    private String myVersionName() {
        try {
            PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
            return pi.versionName == null ? "?" : pi.versionName;
        } catch (Exception e) {
            return "?";
        }
    }

    private static String sha256(File f) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (InputStream in = new FileInputStream(f)) {
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
        }
        StringBuilder sb = new StringBuilder();
        for (byte b : md.digest()) sb.append(String.format("%02x", b));
        return sb.toString();
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    // ------------------------------------------------------ helpers -------
    private static String msgOf(Exception e) {
        String m = e.getMessage();
        return m == null ? e.getClass().getSimpleName() : m;
    }

    private static String human(long n) {
        if (n <= 0) return "-";
        double x = n;
        String[] units = {"B", "KB", "MB", "GB", "TB"};
        int i = 0;
        while (x >= 1024 && i < units.length - 1) {
            x /= 1024;
            i++;
        }
        return i == 0 ? String.format(Locale.US, "%.0f %s", x, units[i])
                : String.format(Locale.US, "%.1f %s", x, units[i]);
    }

    private class ItemAdapter extends BaseAdapter {
        @Override
        public int getCount() {
            return items.size();
        }

        @Override
        public Object getItem(int position) {
            return items.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            LinearLayout row;
            TextView title;
            TextView sub;
            if (convertView instanceof LinearLayout) {
                row = (LinearLayout) convertView;
                title = (TextView) row.getChildAt(0);
                sub = (TextView) row.getChildAt(1);
            } else {
                row = new LinearLayout(MainActivity.this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.setPadding(dp(6), dp(8), dp(6), dp(8));
                title = new TextView(MainActivity.this);
                title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
                sub = new TextView(MainActivity.this);
                sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
                sub.setTextColor(Color.GRAY);
                row.addView(title);
                row.addView(sub);
                android.util.TypedValue tvAttr = new android.util.TypedValue();
                if (MainActivity.this.getTheme().resolveAttribute(android.R.attr.selectableItemBackground, tvAttr, true)) {
                    row.setBackgroundResource(tvAttr.resourceId);
                }
            }
            final int pos = position;
            row.setClickable(true);
            row.setOnClickListener(v -> onItemTap(pos));
            row.setOnLongClickListener(v -> {
                confirmDelete(pos);
                return true;
            });
            JSONObject it = items.get(position);
            boolean isText = "text".equals(it.optString("kind"));
            title.setText((isText ? "📝 " : "📄 ") + it.optString("name"));
            String when = "";
            try {
                when = timeFmt.format(new Date((long) (it.optDouble("created_at") * 1000)));
            } catch (Exception ignored) {
            }
            sub.setText(human(it.optLong("size")) + " · " + when + " · " + it.optString("src"));
            return row;
        }
    }
}
