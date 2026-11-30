#pragma once

#include "core/symbol/IGroupLinked.h"
#include "screens/common/IStatefulScreen.h"

#include <QJsonArray>
#include <QJsonObject>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QPushButton>
#include <QTableWidget>
#include <QTextBrowser>
#include <QWidget>

namespace fincept::screens {

/// Native Qt6 screen for the Fundamental Analysis Agent Council (ELI-1372).
/// Runs asynchronously via PythonRunner (`scripts/fundamental_council/cli.py`).
class FundamentalCouncilScreen : public QWidget, public IStatefulScreen, public IGroupLinked {
    Q_OBJECT
    Q_INTERFACES(fincept::IGroupLinked)

  public:
    explicit FundamentalCouncilScreen(QWidget* parent = nullptr);

    void restore_state(const QVariantMap& state) override;
    QVariantMap save_state() const override;
    QString state_key() const override { return QStringLiteral("fundamental_council"); }

    void set_group(SymbolGroup g) override { link_group_ = g; }
    SymbolGroup group() const override { return link_group_; }
    void on_group_symbol_changed(const SymbolRef& ref) override;
    SymbolRef current_symbol() const override;

    void set_symbol(const QString& symbol, bool auto_load_latest = true);

  private slots:
    void on_run_council();
    void on_load_history();
    void on_history_selected(int row);

  private:
    void build_ui();
    void render_run(const QJsonObject& run);
    void update_budget_label(const QJsonObject& budget, const QJsonObject& caps);
    void set_busy(bool busy, const QString& status_text);

    SymbolGroup link_group_ = SymbolGroup::None;
    QString current_symbol_ = QStringLiteral("NVDA");
    QJsonArray history_cache_;

    QLineEdit* symbol_edit_ = nullptr;
    QPushButton* run_btn_ = nullptr;
    QPushButton* refresh_hist_btn_ = nullptr;
    QLabel* budget_label_ = nullptr;
    QLabel* status_label_ = nullptr;

    QListWidget* history_list_ = nullptr;
    QTableWidget* facts_table_ = nullptr;
    QTextBrowser* council_view_ = nullptr;
};

} // namespace fincept::screens
