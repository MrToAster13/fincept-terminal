#include "screens/x_sentiment/XSentimentScreen.h"

#include "python/PythonRunner.h"

#include <QHBoxLayout>
#include <QHeaderView>
#include <QJsonDocument>
#include <QPointer>
#include <QVBoxLayout>

namespace fincept::screens {

namespace {

QString fmt_pct(const QJsonValue& v) {
    if (v.isNull() || v.isUndefined())
        return QStringLiteral("—");
    return QString::number(v.toDouble() * 100.0, 'f', 1) + QLatin1Char('%');
}

QString fmt_val(const QJsonValue& v) {
    if (v.isNull() || v.isUndefined())
        return QStringLiteral("—");
    const double d = v.toDouble();
    return (d > 0.0 ? QStringLiteral("+") : QString()) + QString::number(d, 'f', 2);
}

QString fmt_z(const QJsonValue& v) {
    if (v.isNull() || v.isUndefined())
        return QStringLiteral("—");
    const double d = v.toDouble();
    return (d > 0.0 ? QStringLiteral("+") : QString()) + QString::number(d, 'f', 2) + QStringLiteral("σ");
}

} // namespace

XSentimentScreen::XSentimentScreen(QWidget* parent) : QWidget(parent) {
    build_ui();
    on_load_summary();
}

void XSentimentScreen::build_ui() {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(10, 10, 10, 10);
    root->setSpacing(8);

    // Header bar
    auto* bar = new QHBoxLayout();
    auto* title = new QLabel(tr("X.com Sentiment Analysis"), this);
    QFont tf = title->font();
    tf.setBold(true);
    tf.setPointSize(tf.pointSize() + 2);
    title->setFont(tf);
    bar->addWidget(title);

    bar->addSpacing(12);
    bar->addWidget(new QLabel(tr("Timelines (x-reader):"), this));
    accounts_edit_ = new QLineEdit(QStringLiteral("jvisserlabs"), this);
    accounts_edit_->setPlaceholderText(tr("comma-separated handles, e.g. jvisserlabs"));
    accounts_edit_->setMaximumWidth(260);
    bar->addWidget(accounts_edit_);

    reload_btn_ = new QPushButton(tr("Reload"), this);
    refresh_btn_ = new QPushButton(tr("Ingest & Score"), this);
    flag_btn_ = new QPushButton(tr("Flag Spot Check"), this);
    bar->addWidget(reload_btn_);
    bar->addWidget(refresh_btn_);
    bar->addWidget(flag_btn_);

    bar->addStretch(1);
    status_label_ = new QLabel(tr("Ready"), this);
    bar->addWidget(status_label_);
    root->addLayout(bar);

    tabs_ = new QTabWidget(this);

    // Tab 1: Asset Sentiment Board + Detail
    auto* board_page = new QWidget(this);
    auto* board_layout = new QVBoxLayout(board_page);
    board_layout->setContentsMargins(0, 0, 0, 0);
    auto* splitter = new QSplitter(Qt::Horizontal, board_page);

    signals_table_ = new QTableWidget(0, 8, splitter);
    signals_table_->setHorizontalHeaderLabels({
        tr("Asset"),
        tr("4h Bull%"),
        tr("4h Val"),
        tr("1d Bull%"),
        tr("1d Val"),
        tr("Mentions / Z"),
        tr("Crowded"),
        tr("Status / Abstain"),
    });
    signals_table_->setSelectionBehavior(QAbstractItemView::SelectRows);
    signals_table_->setSelectionMode(QAbstractItemView::SingleSelection);
    signals_table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    signals_table_->horizontalHeader()->setStretchLastSection(true);
    signals_table_->verticalHeader()->setVisible(false);

    detail_view_ = new QTextBrowser(splitter);
    detail_view_->setOpenExternalLinks(true);
    detail_view_->setPlaceholderText(tr("Select an asset row to inspect classified posts, segment scores, and source health."));

    splitter->addWidget(signals_table_);
    splitter->addWidget(detail_view_);
    splitter->setStretchFactor(0, 3);
    splitter->setStretchFactor(1, 2);
    board_layout->addWidget(splitter);
    tabs_->addTab(board_page, tr("Sentiment Board"));

    // Tab 2: Weekly Spot Checks
    auto* spot_page = new QWidget(this);
    auto* spot_layout = new QVBoxLayout(spot_page);
    auto* spot_actions = new QHBoxLayout();
    mark_right_btn_ = new QPushButton(tr("Mark Right"), spot_page);
    mark_wrong_btn_ = new QPushButton(tr("Mark Wrong"), spot_page);
    spot_actions->addWidget(mark_right_btn_);
    spot_actions->addWidget(mark_wrong_btn_);
    spot_actions->addStretch(1);
    spot_layout->addLayout(spot_actions);

    spot_table_ = new QTableWidget(0, 6, spot_page);
    spot_table_->setHorizontalHeaderLabels({
        tr("ID"),
        tr("Week"),
        tr("Asset"),
        tr("Reason"),
        tr("Verdict"),
        tr("Post"),
    });
    spot_table_->setSelectionBehavior(QAbstractItemView::SelectRows);
    spot_table_->setSelectionMode(QAbstractItemView::SingleSelection);
    spot_table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    spot_table_->horizontalHeader()->setStretchLastSection(true);
    spot_table_->verticalHeader()->setVisible(false);
    spot_layout->addWidget(spot_table_);
    tabs_->addTab(spot_page, tr("Weekly Spot Checks"));

    root->addWidget(tabs_, 1);

    connect(reload_btn_, &QPushButton::clicked, this, &XSentimentScreen::on_load_summary);
    connect(refresh_btn_, &QPushButton::clicked, this, &XSentimentScreen::on_refresh_clicked);
    connect(flag_btn_, &QPushButton::clicked, this, &XSentimentScreen::on_flag_selected);
    connect(signals_table_, &QTableWidget::itemSelectionChanged, this, &XSentimentScreen::on_asset_selected);
    connect(mark_right_btn_, &QPushButton::clicked, this, [this]() { on_mark_spot_check(false); });
    connect(mark_wrong_btn_, &QPushButton::clicked, this, [this]() { on_mark_spot_check(true); });
}

void XSentimentScreen::restore_state(const QVariantMap& state) {
    if (const QString accounts = state.value(QStringLiteral("accounts")).toString(); !accounts.isEmpty())
        accounts_edit_->setText(accounts);
    if (const QString sym = state.value(QStringLiteral("symbol")).toString(); !sym.isEmpty())
        select_symbol(sym);
}

QVariantMap XSentimentScreen::save_state() const {
    return {
        {QStringLiteral("accounts"), accounts_edit_->text().trimmed()},
        {QStringLiteral("symbol"), selected_symbol_},
    };
}

void XSentimentScreen::on_group_symbol_changed(const SymbolRef& ref) {
    if (!ref.symbol.isEmpty())
        select_symbol(ref.symbol.toUpper());
}

SymbolRef XSentimentScreen::current_symbol() const {
    SymbolRef ref;
    ref.symbol = selected_symbol_;
    return ref;
}

void XSentimentScreen::set_busy(bool busy, const QString& status_text) {
    reload_btn_->setEnabled(!busy);
    refresh_btn_->setEnabled(!busy);
    flag_btn_->setEnabled(!busy);
    status_label_->setText(status_text);
}

void XSentimentScreen::on_load_summary() {
    set_busy(true, tr("Loading X sentiment..."));
    QPointer<XSentimentScreen> self(this);
    python::PythonRunner::instance().run(
        QStringLiteral("x_sentiment/cli.py"),
        {QStringLiteral("summary")},
        [self](python::PythonResult res) {
            if (!self)
                return;
            if (!res.success) {
                self->set_busy(false, tr("Error: %1").arg(res.error));
                return;
            }
            const auto doc = QJsonDocument::fromJson(res.output.toUtf8());
            if (!doc.isObject()) {
                self->set_busy(false, tr("Invalid JSON from x_sentiment"));
                return;
            }
            self->apply_summary(doc.object());
            self->set_busy(false, tr("As of %1").arg(doc.object().value(QStringLiteral("as_of")).toString()));
        });
}

void XSentimentScreen::on_refresh_clicked() {
    set_busy(true, tr("Ingesting timelines & scoring..."));
    QStringList args{QStringLiteral("refresh")};
    const QString accts = accounts_edit_->text().trimmed();
    if (!accts.isEmpty())
        args << QStringLiteral("--accounts") << accts;

    QPointer<XSentimentScreen> self(this);
    python::PythonRunner::instance().run(
        QStringLiteral("x_sentiment/cli.py"),
        args,
        [self](python::PythonResult res) {
            if (!self)
                return;
            if (!res.success) {
                self->set_busy(false, tr("Refresh failed: %1").arg(res.error));
                return;
            }
            const auto doc = QJsonDocument::fromJson(res.output.toUtf8());
            const auto obj = doc.object();
            self->apply_summary(obj.value(QStringLiteral("summary")).toObject());
            const int labeled = obj.value(QStringLiteral("labeled")).toInt();
            const QString llm_err = obj.value(QStringLiteral("llm_error")).toString();
            const QString msg = llm_err.isEmpty()
                ? tr("Refreshed (%1 labeled)").arg(labeled)
                : tr("Refreshed (%1 labeled; LLM: %2)").arg(labeled).arg(llm_err);
            self->set_busy(false, msg);
        });
}

void XSentimentScreen::apply_summary(const QJsonObject& obj) {
    rows_cache_ = obj.value(QStringLiteral("rows")).toArray();
    signals_table_->setRowCount(rows_cache_.size());

    for (int i = 0; i < rows_cache_.size(); ++i) {
        const auto row = rows_cache_.at(i).toObject();
        const QString asset = row.value(QStringLiteral("asset")).toString();
        const auto h4 = row.value(QStringLiteral("h4")).toObject();
        const auto d1 = row.value(QStringLiteral("d1")).toObject();

        const bool crowded = h4.value(QStringLiteral("crowding_flag")).toBool() ||
                             d1.value(QStringLiteral("crowding_flag")).toBool();
        const QString abstain = !h4.isEmpty() && !h4.value(QStringLiteral("abstain_reason")).isNull()
            ? h4.value(QStringLiteral("abstain_reason")).toString()
            : (!d1.isEmpty() && !d1.value(QStringLiteral("abstain_reason")).isNull()
                   ? d1.value(QStringLiteral("abstain_reason")).toString()
                   : (h4.isEmpty() && d1.isEmpty() ? QStringLiteral("NO_DATA") : QStringLiteral("OK")));

        const QString mentions = h4.isEmpty()
            ? QStringLiteral("—")
            : QStringLiteral("%1 (%2)").arg(h4.value(QStringLiteral("mention_count")).toInt())
                  .arg(fmt_z(h4.value(QStringLiteral("mention_zscore"))));

        signals_table_->setItem(i, 0, new QTableWidgetItem(asset));
        signals_table_->setItem(i, 1, new QTableWidgetItem(fmt_pct(h4.value(QStringLiteral("bull_share")))));
        signals_table_->setItem(i, 2, new QTableWidgetItem(fmt_val(h4.value(QStringLiteral("value")))));
        signals_table_->setItem(i, 3, new QTableWidgetItem(fmt_pct(d1.value(QStringLiteral("bull_share")))));
        signals_table_->setItem(i, 4, new QTableWidgetItem(fmt_val(d1.value(QStringLiteral("value")))));
        signals_table_->setItem(i, 5, new QTableWidgetItem(mentions));
        signals_table_->setItem(i, 6, new QTableWidgetItem(crowded ? QStringLiteral("CROWDED") : QString()));
        signals_table_->setItem(i, 7, new QTableWidgetItem(abstain));
    }
    signals_table_->resizeColumnsToContents();
    populate_spot_checks(obj.value(QStringLiteral("spot_checks")).toObject());

    if (!selected_symbol_.isEmpty())
        select_symbol(selected_symbol_);
}

void XSentimentScreen::select_symbol(const QString& symbol) {
    selected_symbol_ = symbol.toUpper();
    for (int i = 0; i < signals_table_->rowCount(); ++i) {
        if (signals_table_->item(i, 0) && signals_table_->item(i, 0)->text() == selected_symbol_) {
            signals_table_->selectRow(i);
            return;
        }
    }
}

void XSentimentScreen::on_asset_selected() {
    const int r = signals_table_->currentRow();
    if (r < 0 || r >= rows_cache_.size())
        return;
    const auto row = rows_cache_.at(r).toObject();
    selected_symbol_ = row.value(QStringLiteral("asset")).toString();
    populate_detail(row);
}

void XSentimentScreen::populate_detail(const QJsonObject& row) {
    const QString asset = row.value(QStringLiteral("asset")).toString();
    const auto d1 = row.value(QStringLiteral("d1")).toObject();
    const auto extras = d1.value(QStringLiteral("extras")).toObject();

    QString html;
    html += QStringLiteral("<h3>%1 — X.com Sentiment Detail</h3>").arg(asset.toHtmlEscaped());
    html += QStringLiteral("<p><b>Source:</b> %1 &nbsp;|&nbsp; <b>Last run:</b> %2 &nbsp;|&nbsp; <b>Outcome:</b> %3</p>")
                .arg(extras.value(QStringLiteral("source")).toString(QStringLiteral("none")).toHtmlEscaped())
                .arg(extras.value(QStringLiteral("last_run_at")).toString(QStringLiteral("never")).toHtmlEscaped())
                .arg(extras.value(QStringLiteral("last_outcome")).toString(QStringLiteral("none")).toHtmlEscaped());

    const auto segs = extras.value(QStringLiteral("segment_scores")).toArray();
    if (!segs.isEmpty()) {
        html += QStringLiteral("<h4>Multi-Asset Segment Posts (%1)</h4><ul>").arg(segs.size());
        for (const auto& sv : segs) {
            const auto so = sv.toObject();
            html += QStringLiteral("<li><b>@%1</b>: %2</li>")
                        .arg(so.value(QStringLiteral("author")).toString().toHtmlEscaped())
                        .arg(so.value(QStringLiteral("text")).toString().toHtmlEscaped());
        }
        html += QStringLiteral("</ul>");
    }

    const auto ev = extras.value(QStringLiteral("evidence")).toArray();
    html += QStringLiteral("<h4>Classified Evidence (%1)</h4>").arg(ev.size());
    if (ev.isEmpty()) {
        html += QStringLiteral("<p>No classified posts in the last 24 hours.</p>");
    } else {
        html += QStringLiteral("<ul>");
        for (const auto& ev_item : ev) {
            const auto eo = ev_item.toObject();
            html += QStringLiteral("<li><b>[%1]</b> @%2 — %3 (<a href=\"%4\">link</a>)</li>")
                        .arg(eo.value(QStringLiteral("stance")).toString().toUpper().toHtmlEscaped())
                        .arg(eo.value(QStringLiteral("author")).toString().toHtmlEscaped())
                        .arg(eo.value(QStringLiteral("text")).toString().toHtmlEscaped())
                        .arg(eo.value(QStringLiteral("url")).toString().toHtmlEscaped());
        }
        html += QStringLiteral("</ul>");
    }
    detail_view_->setHtml(html);
}

void XSentimentScreen::populate_spot_checks(const QJsonObject& sc) {
    const auto items = sc.value(QStringLiteral("items")).toArray();
    spot_table_->setRowCount(items.size());
    for (int i = 0; i < items.size(); ++i) {
        const auto it = items.at(i).toObject();
        const QJsonValue mw = it.value(QStringLiteral("marked_wrong"));
        const QString verdict = mw.isNull() ? QStringLiteral("Pending")
                                            : (mw.toBool() ? QStringLiteral("WRONG") : QStringLiteral("OK"));
        spot_table_->setItem(i, 0, new QTableWidgetItem(QString::number(it.value(QStringLiteral("id")).toInt())));
        spot_table_->setItem(i, 1, new QTableWidgetItem(it.value(QStringLiteral("week")).toString()));
        spot_table_->setItem(i, 2, new QTableWidgetItem(it.value(QStringLiteral("asset")).toString()));
        spot_table_->setItem(i, 3, new QTableWidgetItem(it.value(QStringLiteral("flag_reason")).toString()));
        spot_table_->setItem(i, 4, new QTableWidgetItem(verdict));
        spot_table_->setItem(i, 5, new QTableWidgetItem(it.value(QStringLiteral("text")).toString()));
    }
    spot_table_->resizeColumnsToContents();
}

void XSentimentScreen::on_flag_selected() {
    if (selected_symbol_.isEmpty()) {
        status_label_->setText(tr("Select an asset row first."));
        return;
    }
    set_busy(true, tr("Flagging %1...").arg(selected_symbol_));
    QPointer<XSentimentScreen> self(this);
    python::PythonRunner::instance().run(
        QStringLiteral("x_sentiment/cli.py"),
        {QStringLiteral("flag"), QStringLiteral("--symbol"), selected_symbol_},
        [self](python::PythonResult res) {
            if (!self)
                return;
            if (!res.success) {
                self->set_busy(false, tr("Flag failed: %1").arg(res.error));
                return;
            }
            self->on_load_summary();
        });
}

void XSentimentScreen::on_mark_spot_check(bool wrong) {
    const int r = spot_table_->currentRow();
    if (r < 0 || !spot_table_->item(r, 0))
        return;
    const QString id_str = spot_table_->item(r, 0)->text();
    set_busy(true, tr("Updating spot check #%1...").arg(id_str));
    QPointer<XSentimentScreen> self(this);
    python::PythonRunner::instance().run(
        QStringLiteral("x_sentiment/cli.py"),
        {QStringLiteral("mark-wrong"), QStringLiteral("--id"), id_str, QStringLiteral("--wrong"),
         wrong ? QStringLiteral("1") : QStringLiteral("0")},
        [self](python::PythonResult res) {
            if (!self)
                return;
            if (!res.success) {
                self->set_busy(false, tr("Update failed: %1").arg(res.error));
                return;
            }
            self->on_load_summary();
        });
}

} // namespace fincept::screens
