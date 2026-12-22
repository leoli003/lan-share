package com.lanshare.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.content.res.ColorStateList;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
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
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** lan-share Android client: list / download / delete / copy text + upload (also a system share target). */
public class MainActivity extends Activity {

    // ---- design tokens (modern dark) ------------------------------------
    private static final int C_BG = 0xFF0E1116;
    private static final int C_CARD = 0xFF171C24;
    private static final int C_STROKE = 0xFF242C38;
    private static final int C_TEXT = 0xFFEAF0F8;
    private static final int C_SUB = 0xFF8A94A6;
    private static final int C_ACCENT = 0xFF5B8CFF;
    private static final int C_PURPLE = 0xFF8B5CF6;
    private static final int C_FILL_TEXT = 0xFF0E1116;

    private final Api api = new Api();
    private final ExecutorService pool = Executors.newCachedThreadPool();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final List<JSONObject> items = new ArrayList<>();
    private final SimpleDateFormat timeFmt = new SimpleDateFormat("MM-dd HH:mm", Locale.getDefault());

    private ItemAdapter adapter;
    private TextView status;
    private TextView uploadBtn, textBtn, selectBtn;
    private boolean refreshing;
    private boolean uploading;
    private boolean resumed;
    private boolean selectMode;
    private final Set<String> checkedIds = new HashSet<>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(buildUi());
        adapter = new ItemAdapter();
        ListView list = findViewById(android.R.id.list);
        list.setAdapter(adapter);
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
        final int pad = dp(14);
        final LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(C_BG);
        root.setPadding(pad, pad, pad, dp(10));
        // targetSdk 35+ draws edge-to-edge: keep content clear of status/navigation
        // bars, otherwise the system bars overlay (and swallow touches on) the top.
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
            v.setPadding(pad + l, pad + t, pad + r, dp(10) + b);
            return insets;
        });

        // ---- header ----
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);

        LinearLayout titles = new LinearLayout(this);
        titles.setOrientation(LinearLayout.VERTICAL);
        TextView appTitle = new TextView(this);
        appTitle.setText("LanShare");
        appTitle.setTextColor(C_TEXT);
        appTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 25);
        appTitle.setTypeface(appTitle.getTypeface(), Typeface.BOLD);
        appTitle.setLetterSpacing(-0.02f);
        status = new TextView(this);
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        status.setTextColor(C_SUB);
        status.setText("正在连接…");
        status.setPadding(0, dp(3), 0, 0);
        titles.addView(appTitle);
        titles.addView(status);
        header.addView(titles, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView update = pill("更新", C_ACCENT, false);
        update.setOnClickListener(v -> checkUpdate());
        header.addView(update);
        TextView refresh = pill("刷新", C_ACCENT, true);
        refresh.setOnClickListener(v -> refresh());
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rlp.leftMargin = dp(8);
        header.addView(refresh, rlp);
        root.addView(header);

        // ---- list ----
        ListView list = new ListView(this);
        list.setId(android.R.id.list);
        list.setBackgroundColor(Color.TRANSPARENT);
        list.setDivider(new ColorDrawable(Color.TRANSPARENT));
        list.setDividerHeight(dp(10));
        list.setClipToPadding(false);
        list.setPadding(0, dp(12), 0, dp(4));
        list.setSelector(new ColorDrawable(Color.TRANSPARENT));
        list.setVerticalScrollBarEnabled(false);
        root.addView(list, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // ---- bottom actions ----
        LinearLayout bottom = new LinearLayout(this);
        bottom.setOrientation(LinearLayout.HORIZONTAL);
        bottom.setPadding(0, dp(8), 0, 0);
        uploadBtn = bigButton("上传文件", true);
        uploadBtn.setOnClickListener(v -> { if (selectMode) exitSelectMode(); else pickFiles(); });
        textBtn = bigButton("新建文字", false);
        textBtn.setOnClickListener(v -> { if (selectMode) selectAll(); else newTextDialog(); });
        selectBtn = bigButton("全选", false);
        selectBtn.setOnClickListener(v -> { if (selectMode) confirmDeleteSelected(); else enterSelectMode(); });
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(0, dp(50), 1f);
        blp.rightMargin = dp(10);
        LinearLayout.LayoutParams blp2 = new LinearLayout.LayoutParams(0, dp(50), 1f);
        blp2.rightMargin = dp(10);
        bottom.addView(uploadBtn, blp);
        bottom.addView(textBtn, blp2);
        bottom.addView(selectBtn, new LinearLayout.LayoutParams(0, dp(50), 1f));
        root.addView(bottom);

        TextView hint = new TextView(this);
        hint.setText("点条目查看 / 下载 · 长按更多操作 · 「全选」勾选批量删除");
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        hint.setTextColor(0xFF5B6472);
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(0, dp(8), 0, 0);
        root.addView(hint);

        getWindow().setStatusBarColor(C_BG);
        getWindow().setNavigationBarColor(C_BG);
        return root;
    }

    private GradientDrawable rounded(int fill, int radius, int strokeColor, int strokeW) {
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.RECTANGLE);
        g.setCornerRadius(radius);
        g.setColor(fill);
        if (strokeW > 0) g.setStroke(strokeW, strokeColor);
        return g;
    }

    private void applyRipple(View v, int radius) {
        if (Build.VERSION.SDK_INT >= 23) {
            GradientDrawable mask = rounded(0xFFFFFFFF, radius, 0, 0);
            v.setForeground(new RippleDrawable(
                    ColorStateList.valueOf(0x33FFFFFF), null, mask));
        }
    }

    private TextView pill(String text, int accent, boolean filled) {
        TextView b = new TextView(this);
        b.setText(text);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        b.setTextColor(filled ? C_FILL_TEXT : accent);
        b.setGravity(Gravity.CENTER);
        b.setTypeface(b.getTypeface(), Typeface.BOLD);
        b.setPadding(dp(16), dp(8), dp(16), dp(8));
        b.setBackground(rounded(filled ? accent : Color.TRANSPARENT, dp(22), accent, dp(1)));
        b.setClickable(true);
        b.setFocusable(true);
        applyRipple(b, dp(22));
        return b;
    }

    private TextView bigButton(String text, boolean filled) {
        TextView b = new TextView(this);
        b.setText(text);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        b.setTextColor(filled ? Color.WHITE : C_ACCENT);
        b.setGravity(Gravity.CENTER);
        b.setTypeface(b.getTypeface(), Typeface.BOLD);
        b.setBackground(rounded(filled ? C_ACCENT : C_CARD, dp(14), filled ? 0 : C_ACCENT, dp(1)));
        b.setClickable(true);
        b.setFocusable(true);
        applyRipple(b, dp(14));
        return b;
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
                    refreshing = false;
                    if (selectMode) {
                        Set<String> live = new HashSet<>();
                        for (JSONObject o : fresh) live.add(o.optString("id"));
                        checkedIds.retainAll(live);
                        if (fresh.isEmpty()) {
                            exitSelectMode();
                        } else {
                            applySelectMode();
                            adapter.notifyDataSetChanged();
                            setStatus("已选 " + checkedIds.size() + " / " + items.size()
                                    + " 条 · 勾选后点「删除所选」");
                        }
                    } else {
                        adapter.notifyDataSetChanged();
                        setStatus("已连接 " + api.base() + " · " + fresh.size() + " 条");
                    }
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
        if (position < 0 || position >= items.size()) return;
        JSONObject it = items.get(position);
        if ("text".equals(it.optString("kind"))) {
            final String text = it.optString("text");
            new AlertDialog.Builder(this, R.style.DarkDialog)
                    .setTitle(it.optString("name"))
                    .setMessage(text)
                    .setNegativeButton("关闭", null)
                    .setPositiveButton("复制", (d, w) -> copyToClipboard(text))
                    .show();
        } else {
            confirmDownload(it);
        }
    }

    private void showItemMenu(int position) {
        if (position < 0 || position >= items.size()) return;
        final JSONObject it = items.get(position);
        final boolean isText = "text".equals(it.optString("kind"));
        final List<String> actions = new ArrayList<>();
        if (isText) actions.add("复制文字");
        else actions.add("下载");
        actions.add("删除");
        final String[] arr = actions.toArray(new String[0]);
        new AlertDialog.Builder(this, R.style.DarkDialog)
                .setTitle(it.optString("name"))
                .setItems(arr, (d, w) -> {
                    String sel = arr[w];
                    if (sel.equals("复制文字")) copyToClipboard(it.optString("text"));
                    else if (sel.equals("下载")) confirmDownload(it);
                    else if (sel.equals("删除")) confirmDelete(position);
                })
                .show();
    }

    private void copyToClipboard(String text) {
        if (text == null) text = "";
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        cm.setPrimaryClip(ClipData.newPlainText("LanShare", text));
        Toast.makeText(this, "已复制到剪贴板", Toast.LENGTH_SHORT).show();
    }

    private void confirmDownload(JSONObject it) {
        new AlertDialog.Builder(this, R.style.DarkDialog)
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
                File cacheCopy = null;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentResolver cr = getContentResolver();
                    // Overwrite: drop any earlier download of ours with the same name, otherwise
                    // MediaStore silently inserts a renamed copy ("name (1).ext").
                    try (Cursor old = cr.query(MediaStore.Downloads.EXTERNAL_CONTENT_URI,
                            new String[]{MediaStore.Downloads._ID},
                            MediaStore.Downloads.DISPLAY_NAME + "=?",
                            new String[]{name}, null)) {
                        if (old != null) {
                            while (old.moveToNext()) {
                                cr.delete(ContentUris.withAppendedId(
                                        MediaStore.Downloads.EXTERNAL_CONTENT_URI, old.getLong(0)),
                                        null, null);
                            }
                        }
                    } catch (Exception ignored) {
                    }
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
                    cacheCopy = copyToCache(cr, uri, name);
                } else {
                    File dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                    if (dir == null) dir = getFilesDir();
                    dir.mkdirs();
                    File f = new File(dir, name);
                    try (OutputStream os = new FileOutputStream(f)) {
                        api.download(id, os, null);
                    }
                    where = f.getAbsolutePath();
                    cacheCopy = copyToCache(f, name);
                }
                final String w = where;
                final File open = cacheCopy;
                final boolean isApk = name.toLowerCase(Locale.ROOT).endsWith(".apk");
                ui.post(() -> {
                    setStatus("已下载 " + name);
                    Toast.makeText(this, "已保存到 " + w, Toast.LENGTH_LONG).show();
                    AlertDialog.Builder b = new AlertDialog.Builder(this, R.style.DarkDialog)
                            .setTitle(isApk ? "下载完成 · 可安装" : "下载完成")
                            .setMessage("已保存到 " + w + "\n\n"
                                    + (isApk ? "这是安卓安装包，是否现在安装？" : "是否打开这个文件？"))
                            .setNegativeButton("取消", null);
                    if (open != null && open.exists()) {
                        b.setPositiveButton(isApk ? "安装" : "打开", (d, x) -> {
                            if (isApk) installFile(open);
                            else openWith(open, mime);
                        });
                    } else {
                        b.setPositiveButton("知道了", null);
                    }
                    b.show();
                });
            } catch (Exception e) {
                ui.post(() -> {
                    setStatus("下载失败：" + msgOf(e));
                    Toast.makeText(this, "下载失败：" + msgOf(e), Toast.LENGTH_LONG).show();
                });
            }
        });
    }

    /** Copy a downloaded item into cache so it can be opened/installed via our content provider. */
    private File copyToCache(ContentResolver cr, Uri src, String name) {
        try (InputStream in = cr.openInputStream(src)) {
            return writeCache(in, name);
        } catch (Exception e) {
            return null;
        }
    }

    private File copyToCache(File src, String name) {
        try (InputStream in = new FileInputStream(src)) {
            return writeCache(in, name);
        } catch (Exception e) {
            return null;
        }
    }

    private File writeCache(InputStream in, String name) throws IOException {
        if (in == null) throw new IOException("无法读取下载文件");
        File dir = getCacheDir();
        File f = new File(dir, "dl_" + safeName(name));
        // drop stale downloads so cache does not grow unbounded
        File[] olds = dir.listFiles();
        if (olds != null) {
            for (File o : olds) {
                if (o.isFile() && o.getName().startsWith("dl_") && !o.getName().equals(f.getName())) {
                    //noinspection ResultOfMethodCallIgnored
                    o.delete();
                }
            }
        }
        try (OutputStream out = new FileOutputStream(f)) {
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        }
        return f;
    }

    private static String safeName(String name) {
        String s = name == null ? "download" : name.replaceAll("[\\\\/:*?\"<>|]", "_");
        return s.isEmpty() ? "download" : s;
    }

    private void openWith(File f, String mime) {
        try {
            Uri uri = Uri.parse("content://" + ApkProvider.AUTHORITY + "/" + f.getName());
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(uri, TextUtils.isEmpty(mime) ? "*/*" : mime);
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
        } catch (Exception e) {
            toast("没有可打开该文件的应用");
        }
    }

    /** Ask for unknown-source permission if needed, then hand the apk to the system installer. */
    private void installFile(File apk) {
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
        doInstall(apk);
    }

    // --------------------------------------------------- multi-select -----
    private void styleBig(TextView b, String label, int textColor, int fill, int stroke) {
        b.setText(label);
        b.setTextColor(textColor);
        b.setBackground(rounded(fill, dp(14), stroke, dp(1)));
    }

    private void enterSelectMode() {
        if (items.isEmpty()) {
            toast("列表是空的");
            return;
        }
        selectMode = true;
        checkedIds.clear();
        for (JSONObject it : items) checkedIds.add(it.optString("id"));
        applySelectMode();
        adapter.notifyDataSetChanged();
        setStatus("已选 " + checkedIds.size() + " / " + items.size() + " 条 · 勾选后点「删除所选」");
    }

    private void exitSelectMode() {
        selectMode = false;
        checkedIds.clear();
        styleBig(uploadBtn, "上传文件", Color.WHITE, C_ACCENT, 0);
        styleBig(textBtn, "新建文字", C_ACCENT, C_CARD, C_ACCENT);
        styleBig(selectBtn, "全选", C_ACCENT, C_CARD, C_ACCENT);
        adapter.notifyDataSetChanged();
        setStatus("已连接 " + api.base() + " · " + items.size() + " 条");
    }

    private void applySelectMode() {
        if (!selectMode) return;
        styleBig(uploadBtn, "取消", C_TEXT, C_CARD, C_STROKE);
        styleBig(textBtn, "全选", C_TEXT, C_CARD, C_STROKE);
        styleBig(selectBtn, "删除所选 (" + checkedIds.size() + ")", 0xFFFF6B6B, 0xFF241A1E, 0xFF5A2A33);
    }

    private void selectAll() {
        checkedIds.clear();
        for (JSONObject it : items) checkedIds.add(it.optString("id"));
        applySelectMode();
        adapter.notifyDataSetChanged();
        setStatus("已选 " + checkedIds.size() + " / " + items.size() + " 条 · 勾选后点「删除所选」");
    }

    private void toggleCheck(String id) {
        if (!checkedIds.remove(id)) checkedIds.add(id);
        applySelectMode();
        adapter.notifyDataSetChanged();
        setStatus("已选 " + checkedIds.size() + " / " + items.size() + " 条 · 勾选后点「删除所选」");
    }

    private void confirmDeleteSelected() {
        final List<String> ids = new ArrayList<>(checkedIds);
        if (ids.isEmpty()) {
            toast("没有勾选任何条目");
            return;
        }
        new AlertDialog.Builder(this, R.style.DarkDialog)
                .setTitle("删除所选")
                .setMessage("确定删除选中的 " + ids.size() + " 条？\n将直接从服务器删除，其他设备也将看不到。")
                .setNegativeButton("取消", null)
                .setPositiveButton("删除", (d, w) -> doDeleteMany(ids))
                .show();
    }

    private void doDeleteMany(List<String> ids) {
        exitSelectMode();
        setStatus("正在删除 " + ids.size() + " 条…");
        pool.execute(() -> {
            int ok = 0;
            final List<String> fail = new ArrayList<>();
            for (String id : ids) {
                try {
                    api.delete(id);
                    ok++;
                } catch (Exception e) {
                    fail.add(msgOf(e));
                }
            }
            final int done = ok;
            ui.post(() -> {
                Toast.makeText(this, "已删除 " + done + " 条"
                        + (fail.isEmpty() ? "" : "，失败 " + fail.size() + " 条"), Toast.LENGTH_SHORT).show();
                if (!fail.isEmpty()) setStatus("删除失败：" + fail.get(0));
                refresh();
            });
        });
    }

    private void confirmDelete(int position) {
        if (position < 0 || position >= items.size()) return;
        JSONObject it = items.get(position);
        new AlertDialog.Builder(this, R.style.DarkDialog)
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
                    new AlertDialog.Builder(this, R.style.DarkDialog)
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
        box.setPadding(dp(20), dp(8), dp(20), dp(8));
        EditText title = new EditText(this);
        title.setHint("标题（可选）");
        EditText body = new EditText(this);
        body.setHint("内容");
        body.setMinLines(4);
        box.addView(title);
        box.addView(body);
        new AlertDialog.Builder(this, R.style.DarkDialog)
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
        new AlertDialog.Builder(this, R.style.DarkDialog)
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

    private static class Holder {
        LinearLayout card;
        TextView box;
        TextView badge;
        TextView title;
        TextView sub;
        TextView chev;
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
            View v = convertView;
            Holder h;
            if (v == null || !(v.getTag() instanceof Holder)) {
                h = new Holder();
                LinearLayout card = new LinearLayout(MainActivity.this);
                card.setOrientation(LinearLayout.HORIZONTAL);
                card.setGravity(Gravity.CENTER_VERTICAL);
                card.setPadding(dp(14), dp(13), dp(12), dp(13));
                card.setBackground(rounded(C_CARD, dp(16), C_STROKE, dp(1)));
                applyRipple(card, dp(16));

                TextView box = new TextView(MainActivity.this);
                box.setGravity(Gravity.CENTER);
                box.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
                box.setTypeface(box.getTypeface(), Typeface.BOLD);
                box.setVisibility(View.GONE);
                LinearLayout.LayoutParams boxLp = new LinearLayout.LayoutParams(dp(24), dp(24));
                boxLp.rightMargin = dp(10);
                card.addView(box, boxLp);

                TextView badge = new TextView(MainActivity.this);
                badge.setGravity(Gravity.CENTER);
                badge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
                card.addView(badge, new LinearLayout.LayoutParams(dp(42), dp(42)));

                LinearLayout mid = new LinearLayout(MainActivity.this);
                mid.setOrientation(LinearLayout.VERTICAL);
                LinearLayout.LayoutParams mlp = new LinearLayout.LayoutParams(
                        0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
                mlp.leftMargin = dp(12);
                mlp.rightMargin = dp(8);
                TextView title = new TextView(MainActivity.this);
                title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
                title.setTextColor(C_TEXT);
                title.setTypeface(title.getTypeface(), Typeface.BOLD);
                title.setMaxLines(1);
                title.setEllipsize(TextUtils.TruncateAt.END);
                TextView sub = new TextView(MainActivity.this);
                sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
                sub.setTextColor(C_SUB);
                sub.setPadding(0, dp(3), 0, 0);
                sub.setMaxLines(1);
                sub.setEllipsize(TextUtils.TruncateAt.END);
                mid.addView(title);
                mid.addView(sub);
                card.addView(mid, mlp);

                TextView chev = new TextView(MainActivity.this);
                chev.setText("›");
                chev.setTextSize(TypedValue.COMPLEX_UNIT_SP, 22);
                chev.setTextColor(0xFF4A5260);
                card.addView(chev, new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

                h.card = card;
                h.box = box;
                h.badge = badge;
                h.title = title;
                h.sub = sub;
                h.chev = chev;
                card.setTag(h);
                v = card;
            } else {
                h = (Holder) v.getTag();
            }

            JSONObject it = items.get(position);
            boolean isText = "text".equals(it.optString("kind"));
            h.title.setText(it.optString("name"));
            h.badge.setText(isText ? "📝" : "📄");
            h.badge.setBackground(rounded(isText ? 0x338B5CF6 : 0x335B8CFF, dp(12), 0, 0));
            String when = "";
            try {
                when = timeFmt.format(new Date((long) (it.optDouble("created_at") * 1000)));
            } catch (Exception ignored) {
            }
            String src = it.optString("src");
            String meta = isText
                    ? ("文字 · " + when + (src.isEmpty() ? "" : " · " + src))
                    : (human(it.optLong("size")) + " · " + when + (src.isEmpty() ? "" : " · " + src));
            h.sub.setText(meta);

            final String id = it.optString("id");
            boolean on = checkedIds.contains(id);
            h.box.setVisibility(selectMode ? View.VISIBLE : View.GONE);
            h.chev.setVisibility(selectMode ? View.GONE : View.VISIBLE);
            if (selectMode) {
                h.box.setText(on ? "✓" : "");
                h.box.setTextColor(C_FILL_TEXT);
                h.box.setBackground(on
                        ? rounded(C_ACCENT, dp(7), C_ACCENT, dp(1))
                        : rounded(Color.TRANSPARENT, dp(7), 0xFF334052, dp(1)));
            }

            final int pos = position;
            v.setOnClickListener(x -> {
                if (selectMode) toggleCheck(id);
                else onItemTap(pos);
            });
            v.setOnLongClickListener(x -> {
                if (!selectMode) showItemMenu(pos);
                return true;
            });
            return v;
        }
    }
}
