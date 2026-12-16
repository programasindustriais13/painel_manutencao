from django.urls import path
from . import views
from . import views_banda
from . import views_press_cycle

app_name = "production"

urlpatterns = [
    path("", views.production_dashboard, name="dashboard"),
    path("painel/", views.press_overview, name="press_overview"),
    path("painel/evolucao/", views.press_shift_trend, name="press_shift_trend"),
    path("painel/capacidade/", views_press_cycle.capacity, name="press_capacity"),
    path("painel/capacidade/simular/", views_press_cycle.simulate_capacity, name="simulate_press_capacity"),
    path("painel/capacidade/simular-turno/", views_press_cycle.simulate_shift_capacity, name="simulate_shift_capacity"),
    path("cavidades/<int:cavity_id>/corrigir-matriz/", views.correct_cavity_matrix, name="matrix_correct"),
    path("cavidades/<int:cavity_id>/meta-turno/", views.set_cavity_shift_target, name="shift_target_set"),
    path("maquinas/<int:pk>/", views.machine_detail, name="machine_detail"),
    path("maquinas/<int:machine_id>/cavidades/<int:cavity_id>/", views.cavity_detail, name="cavity_detail"),
    path("plano-turno/", views.pcp_plan_list, name="shift_plan"),
    path("metas/", views.pcp_plan_list, name="target_list"),
    path("metas/criar/", views.pcp_plan_create, name="target_create"),
    path("metas/<int:pk>/editar/", views.target_edit, name="target_edit"),
    path("metas/<int:pk>/cancelar/", views.target_cancel, name="target_cancel"),
    path("catalogos/matrizes/", views.catalog_list, name="catalog_list"),
    path("bladders/", views.bladder_list, name="bladder_list"),
    path("bladders/historico/", views.bladder_history, name="bladder_history"),
    path("bladders/detalhe/", views.bladder_detail, name="bladder_detail_query"),
    path("bladders/<int:pk>/", views.bladder_detail, name="bladder_detail"),
    path("pcp/", views.pcp_plan_list, name="pcp_plan_list"),
    path("pcp/nova/", views.pcp_plan_create, name="pcp_plan_create"),
    path("pcp/<int:pk>/", views.pcp_plan_detail, name="pcp_plan_detail"),
    path("pcp/<int:pk>/editar/", views.pcp_plan_edit, name="pcp_plan_edit"),
    path("pcp/<int:pk>/cancelar/", views.pcp_plan_cancel, name="pcp_plan_cancel"),
    path("pcp/<int:pk>/excluir/", views.pcp_plan_delete, name="pcp_plan_delete"),
    path("pcp/api/calcular/", views.pcp_api_calculate, name="pcp_api_calculate"),
    # Central de Configuração SCADA e Cadastro Organizado de XIDs
    path("configuracao-scada/", views.xid_config_dashboard, name="xid_config_dashboard"),
    path("configuracao-scada/ciclo-prensas/", views_press_cycle.configure, name="press_cycle_config"),
    path("configuracao-scada/ciclo-prensas/<int:press_number>/", views_press_cycle.configure, name="press_cycle_config_press"),
    path("configuracao-scada/ciclo-prensas/<int:press_number>/etapas/<int:stage_id>/", views_press_cycle.configure, name="press_cycle_edit_stage"),
    path("configuracao-scada/maquinas/<int:pk>/", views.xid_machine_config, name="xid_machine_config"),
    path("configuracao-scada/globais/", views.xid_global_config, name="xid_global_config"),
    path("configuracao-scada/calandra/", views.xid_calandra_config, name="xid_calandra_config"),
    path("configuracao-scada/caldeira/", views.xid_caldeira_config, name="xid_caldeira_config"),
    path("configuracao-scada/banda-rodagem-2/", views_banda.configure, name="banda_config"),
    path("configuracao-scada/banda-rodagem-2/testar/", views_banda.test_point, name="banda_test_point"),
    path("configuracao-scada/banda-rodagem-2/dry-run/", views_banda.dry_run, name="banda_dry_run"),
    path("configuracao-scada/api/testar-xid/", views.xid_test_api, name="xid_test_api"),
    # Central de Relatórios de Máquinas & Históricos
    path("relatorios/", views.machine_reports_hub, name="machine_reports_hub"),
    path("relatorios/banda-rodagem-2/", views_banda.report, name="banda_report"),
    path("relatorios/banda-rodagem-2/janela/", views_banda.window_stats, name="banda_window_stats"),
    path("relatorios/banda-rodagem-2/exportar-excel/", views_banda.export_excel, name="banda_export_excel"),
    path("relatorios/banda-rodagem-2/ocorrencias/<int:pk>/investigar/", views_banda.investigate, name="banda_investigate"),
    path("relatorios/calandra/", views.calandra_historical_report, name="calandra_report"),
    path("relatorios/calandra/exportar-excel/", views.calandra_export_excel, name="calandra_export_excel"),
    path("relatorios/caldeira/", views.caldeira_historical_report, name="caldeira_report"),
    path("relatorios/caldeira/desempenho/", views.caldeira_performance, name="caldeira_performance"),
    path("relatorios/caldeira/desempenho/exportar-excel/", views.caldeira_performance_excel, name="caldeira_performance_excel"),
    path("relatorios/caldeira/desempenho/configurar/", views.caldeira_performance_settings, name="caldeira_performance_settings"),
    path("relatorios/caldeira/exportar-excel/", views.caldeira_export_excel, name="caldeira_export_excel"),
    path("relatorios/caldeira/exportacao/<uuid:job_id>/", views.caldeira_export_status, name="caldeira_export_status"),
]


