#pragma once

#include "core/symbol/IGroupLinked.h"
#include "screens/common/IStatefulScreen.h"

#include <QJsonArray>
#include <QJsonObject>
#include <QLabel>
#include <QLineEdit>
#include <QPushButton>
#include <QSplitter>
#include <QTabWidget>
#include <QTableWidget>
#include <QTextBrowser>
#include <QWidget>

namespace fincept::screens {

/// Native Qt6 screen for X.com Sentiment Analysis (ELI-1370).
/// Calls `scripts/x_sentiment/cli.py` asynchronously via PythonRunner.
class XSentimentScreen : public QWidget, public IStatefulScreen, public IGroupLinked {
    Q_OBJECT
    Q_INTERFACES(fincept::IGroupLinked)

  public:
    explicit XSentimentScreen(QWidget* parent = nullptr);

    void restore_state(const QVariantMap& state) override;
    QVariantMap save_state() const override;
    QString state_key() const override { return QStringLiteral("x_sentiment"); }

    void set_group(SymbolGroup g) override { link_group_ = g; }
    SymbolGroup group() const override { return link_group_; }
    void on_group_symbol_changed(const SymbolRef& ref) override;
    SymbolRef current_symbol() const override;

  private slots:
    void on_load_summary();
    void on_refresh_clicked();
    void on_asset_selected();
    void on_flag_selected();
    void on_mark_spot_check(bool wrong);

  private:
    void build_ui();
    void apply_summary(const QJsonObject& obj);
    void populate_detail(const QJsonObject& row);
    void populate_spot_checks(const QJsonObject& sc);
    void select_symbol(const QString& symbol);
    void set_busy(bool busy, const QString& status_text);

    SymbolGroup link_group_ = SymbolGroup::None;
    QString selected_symbol_;
    QJsonArray rows_cache_;

    QLineEdit* accounts_edit_ = nullptr;
    QPushButton* reload_btn_ = nullptr;
    QPushButton* refresh_btn_ = nullptr;
    QPushButton* flag_btn_ = nullptr;
    QLabel* status_label_ = nullptr;

    QTabWidget* tabs_ = nullptr;
    QTableWidget* signals_table_ = nullptr;
    QTextBrowser* detail_view_ = nullptr;

    QTableWidget* spot_table_ = nullptr;
    QPushButton* mark_right_btn_ = nullptr;
    QPushButton* mark_wrong_btn_ = nullptr;
};

} // namespace fincept::screens
