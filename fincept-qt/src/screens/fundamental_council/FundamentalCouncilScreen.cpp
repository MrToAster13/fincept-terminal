#include "screens/fundamental_council/FundamentalCouncilScreen.h"

#include "python/PythonRunner.h"

#include <QHBoxLayout>
#include <QHeaderView>
#include <QJsonDocument>
#include <QPointer>
#include <QSplitter>
#include <QVBoxLayout>

namespace fincept::screens {

namespace {

QString role_title(const QString& role) {
    if (role == QLatin1String("value_quality"))
        return QStringLiteral("Value & Quality Analyst");
    if (role == QLatin1String("growth_catalyst"))
        return QStringLiteral("Growth & Catalyst Analyst");
    if (role == QLatin1String("skeptic"))
        return QStringLiteral("Adversarial Skeptic");
    if (role == QLatin1String("reviewer"))
        return QStringLiteral("Synthesis Reviewer");
    return role;
}

} // namespace

FundamentalCouncilScreen::FundamentalCouncilScreen(QWidget* parent) : QWidget(parent) {
    build_ui();
    on_load_history();
}

void FundamentalCouncilScreen::build_ui() {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(10, 10, 10, 10);
    root->setSpacing(8);

    // Top control bar
    auto* bar = new QHBoxLayout();
    auto* title = new QLabel(tr("Fundamental Analysis Agent Council"), this);
    QFont tf = title->font();
    tf.setBold(true);
    tf.setPointSize(tf.pointSize() + 2);
    title->setFont(tf);
    bar->addWidget(title);

    bar->addSpacing(12);
    bar->addWidget(new QLabel(tr("Ticker:"), this));
    symbol_edit_ = new QLineEdit(current_symbol_, this);
    symbol_edit_->setMaximumWidth(120);
    bar->addWidget(symbol_edit_);

    run_btn_ = new QPushButton(tr("Run Council"), this);
    refresh_hist_btn_ = new QPushButton(tr("Refresh History"), this);
    bar->addWidget(run_btn_);
    bar->addWidget(refresh_hist_btn_);

    bar->addStretch(1);
    budget_label_ = new QLabel(tr("Spend: —"), this);
    bar->addWidget(budget_label_);
    bar->addSpacing(10);
    status_label_ = new QLabel(tr("Ready"), this);
    bar->addWidget(status_label_);
    root->addLayout(bar);

    // Main 3-pane splitter: History | FactBook | Council Members
    auto* main_split = new QSplitter(Qt::Horizontal, this);

    history_list_ = new QListWidget(main_split);
    history_list_->setMaximumWidth(240);

    auto* right_split = new QSplitter(Qt::Vertical, main_split);

    facts_table_ = new QTableWidget(0, 3, right_split);
    facts_table_->setHorizontalHeaderLabels({tr("ID"), tr("Fact (Code-Computed)"), tr("Source")});
    facts_table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    facts_table_->horizontalHeader()->setStretchLastSection(false);
    facts_table_->horizontalHeader()->setSectionResizeMode(1, QHeaderView::Stretch);
    facts_table_->verticalHeader()->setVisible(false);

    council_view_ = new QTextBrowser(right_split);
    council_view_->setPlaceholderText(
        tr("Run the Fundamental Analysis Agent Council for any equity to view number-checked analyst theses, "
           "the Adversarial Skeptic verdict, and the Synthesis Reviewer bottom line."));

    right_split->addWidget(facts_table_);
    right_split->addWidget(council_view_);
    right_split->setStretchFactor(0, 2);
    right_split->setStretchFactor(1, 3);

    main_split->addWidget(history_list_);
    main_split->addWidget(right_split);
    main_split->setStretchFactor(0, 1);
    main_split->setStretchFactor(1, 4);
    root->addWidget(main_split, 1);

    connect(run_btn_, &QPushButton::clicked, this, &FundamentalCouncilScreen::on_run_council);
    connect(symbol_edit_, &QLineEdit::returnPressed, this, &FundamentalCouncilScreen::on_run_council);
    connect(refresh_hist_btn_, &QPushButton::clicked, this, &FundamentalCouncilScreen::on_load_history);
    connect(history_list_, &QListWidget::currentRowChanged, this, &FundamentalCouncilScreen::on_history_selected);
}

void FundamentalCouncilScreen::restore_state(const QVariantMap& state) {
    if (const QString sym = state.value(QStringLiteral("symbol")).toString(); !sym.isEmpty())
        set_symbol(sym, true);
}

QVariantMap FundamentalCouncilScreen::save_state() const {
    return {{QStringLiteral("symbol"), current_symbol_}};
}

void FundamentalCouncilScreen::on_group_symbol_changed(const SymbolRef& ref) {
    if (!ref.symbol.isEmpty())
        set_symbol(ref.symbol, true);
}

SymbolRef FundamentalCouncilScreen::current_symbol() const {
    SymbolRef ref;
    ref.symbol = current_symbol_;
    return ref;
}

void FundamentalCouncilScreen::set_symbol(const QString& symbol, bool auto_load_latest) {
    const QString clean = symbol.trimmed().toUpper();
    if (clean.isEmpty())
        return;
    current_symbol_ = clean;
    symbol_edit_->setText(clean);
    if (!auto_load_latest)
        return;

    QPointer<FundamentalCouncilScreen> self(this);
    python::PythonRunner::instance().run(
        QStringLiteral("fundamental_council/cli.py"),
        {QStringLiteral("latest"), QStringLiteral("--symbol"), clean},
        [self](python::PythonResult res) {
            if (!self || !res.success)
                return;
            const auto obj = QJsonDocument::fromJson(res.output.toUtf8()).object();
            self->update_budget_label(obj.value(QStringLiteral("budget")).toObject(),
                                      obj.value(QStringLiteral("caps")).toObject());
            const auto run_val = obj.value(QStringLiteral("run"));
            if (run_val.isObject())
                self->render_run(run_val.toObject());
        });
}

void FundamentalCouncilScreen::set_busy(bool busy, const QString& status_text) {
    run_btn_->setEnabled(!busy);
    refresh_hist_btn_->setEnabled(!busy);
    status_label_->setText(status_text);
}

void FundamentalCouncilScreen::update_budget_label(const QJsonObject& budget, const QJsonObject& caps) {
    if (budget.isEmpty())
        return;
    const double day = budget.value(QStringLiteral("day_usd")).toDouble();
    const double month = budget.value(QStringLiteral("month_usd")).toDouble();
    const double day_cap = caps.value(QStringLiteral("day_usd")).toDouble(5.0);
    const double month_cap = caps.value(QStringLiteral("month_usd")).toDouble(50.0);
    budget_label_->setText(tr("Spend: $%1/$%2 day · $%3/$%4 mo")
                               .arg(day, 0, 'f', 3)
                               .arg(day_cap, 0, 'f', 0)
                               .arg(month, 0, 'f', 3)
                               .arg(month_cap, 0, 'f', 0));
}

void FundamentalCouncilScreen::on_run_council() {
    const QString sym = symbol_edit_->text().trimmed().toUpper();
    if (sym.isEmpty())
        return;
    current_symbol_ = sym;
    set_busy(true, tr("Running Fundamental Council for %1...").arg(sym));

    QPointer<FundamentalCouncilScreen> self(this);
    python::PythonRunner::RunOptions opts;
    opts.timeout_ms = 180000;
    python::PythonRunner::instance().run_with_options(
        QStringLiteral("fundamental_council/cli.py"),
        {QStringLiteral("run"), QStringLiteral("--symbol"), sym},
        opts,
        [self, sym](python::PythonResult res) {
            if (!self)
                return;
            if (!res.success) {
                self->set_busy(false, tr("Council failed: %1").arg(res.error));
                return;
            }
            const auto obj = QJsonDocument::fromJson(res.output.toUtf8()).object();
            self->render_run(obj);
            self->update_budget_label(obj.value(QStringLiteral("budget")).toObject(), {});
            self->set_busy(false, tr("%1 finished (%2)")
                                      .arg(sym)
                                      .arg(obj.value(QStringLiteral("status")).toString()));
            self->on_load_history();
        });
}

void FundamentalCouncilScreen::on_load_history() {
    QPointer<FundamentalCouncilScreen> self(this);
    python::PythonRunner::instance().run(
        QStringLiteral("fundamental_council/cli.py"),
        {QStringLiteral("history"), QStringLiteral("--limit"), QStringLiteral("30")},
        [self](python::PythonResult res) {
            if (!self || !res.success)
                return;
            const auto obj = QJsonDocument::fromJson(res.output.toUtf8()).object();
            self->update_budget_label(obj.value(QStringLiteral("budget")).toObject(),
                                      obj.value(QStringLiteral("caps")).toObject());
            self->history_cache_ = obj.value(QStringLiteral("runs")).toArray();
            self->history_list_->clear();
            for (const auto& rv : self->history_cache_) {
                const auto ro = rv.toObject();
                const QString label = QStringLiteral("%1 · %2 · %3")
                                          .arg(ro.value(QStringLiteral("symbol")).toString())
                                          .arg(ro.value(QStringLiteral("status")).toString())
                                          .arg(ro.value(QStringLiteral("as_of")).toString().left(16));
                self->history_list_->addItem(label);
            }
            if (!self->history_cache_.isEmpty() && self->facts_table_->rowCount() == 0)
                self->render_run(self->history_cache_.at(0).toObject());
        });
}

void FundamentalCouncilScreen::on_history_selected(int row) {
    if (row < 0 || row >= history_cache_.size())
        return;
    render_run(history_cache_.at(row).toObject());
}

void FundamentalCouncilScreen::render_run(const QJsonObject& run) {
    const auto facts = run.value(QStringLiteral("facts")).toArray();
    facts_table_->setRowCount(facts.size());
    for (int i = 0; i < facts.size(); ++i) {
        const auto f = facts.at(i).toObject();
        facts_table_->setItem(i, 0, new QTableWidgetItem(f.value(QStringLiteral("id")).toString()));
        facts_table_->setItem(i, 1, new QTableWidgetItem(f.value(QStringLiteral("text")).toString()));
        facts_table_->setItem(i, 2, new QTableWidgetItem(f.value(QStringLiteral("source")).toString()));
    }
    facts_table_->resizeColumnToContents(0);
    facts_table_->resizeColumnToContents(2);

    const QString sym = run.value(QStringLiteral("symbol")).toString();
    const QString status = run.value(QStringLiteral("status")).toString();
    const QString verdict = run.value(QStringLiteral("skeptic_verdict")).toString(QStringLiteral("n/a"));
    const QString as_of = run.value(QStringLiteral("as_of")).toString();

    QString html;
    html += QStringLiteral("<h3>%1 — Fundamental Council (%2)</h3>").arg(sym.toHtmlEscaped(), status.toHtmlEscaped());
    html += QStringLiteral("<p><b>As of:</b> %1 &nbsp;|&nbsp; <b>Skeptic Verdict:</b> <code>%2</code> &nbsp;|&nbsp; <b>Cost:</b> $%3</p>")
                .arg(as_of.toHtmlEscaped(), verdict.toHtmlEscaped())
                .arg(run.value(QStringLiteral("total_cost_usd")).toDouble(), 0, 'f', 4);

    const auto members = run.value(QStringLiteral("members")).toArray();
    for (const auto& mv : members) {
        const auto m = mv.toObject();
        const QString role = role_title(m.value(QStringLiteral("role")).toString());
        const QString mstatus = m.value(QStringLiteral("status")).toString();
        const QString text = m.value(QStringLiteral("text")).toString();
        const QString watch = m.value(QStringLiteral("watch")).toString();
        const QString problem = m.value(QStringLiteral("problem")).toString();
        QStringList cites;
        for (const auto& cv : m.value(QStringLiteral("cites")).toArray())
            cites << cv.toString();

        html += QStringLiteral("<hr><h4>%1 <small>[%2]</small></h4>").arg(role.toHtmlEscaped(), mstatus.toHtmlEscaped());
        if (!m.value(QStringLiteral("verdict")).isNull()) {
            html += QStringLiteral("<p><b>Verdict:</b> <code>%1</code></p>")
                        .arg(m.value(QStringLiteral("verdict")).toString().toHtmlEscaped());
        }
        html += QStringLiteral("<p>%1</p>").arg(text.toHtmlEscaped());
        if (!watch.isEmpty())
            html += QStringLiteral("<p><b>Watch:</b> %1</p>").arg(watch.toHtmlEscaped());
        if (!cites.isEmpty())
            html += QStringLiteral("<p><small><b>Cites:</b> %1</small></p>").arg(cites.join(QStringLiteral(", ")).toHtmlEscaped());
        if (!problem.isEmpty())
            html += QStringLiteral("<p><small><b>Check note:</b> %1</small></p>").arg(problem.toHtmlEscaped());
    }
    council_view_->setHtml(html);
}

} // namespace fincept::screens
