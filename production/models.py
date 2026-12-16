from django.db import models
from django.core.validators import MinValueValidator
from django.utils import timezone
from django.contrib.auth.models import User
from maintenance.models import Machine, WhatsAppGroup


class ProductionShift(models.Model):
    nome = models.CharField(
        max_length=50,
        verbose_name="Nome do Turno",
        help_text="Ex: 1º Turno, Turno Manhã, etc."
    )
    horario_inicial = models.TimeField(
        verbose_name="Horário Inicial"
    )
    horario_final = models.TimeField(
        verbose_name="Horário Final"
    )
    atravessa_meia_noite = models.BooleanField(
        default=False,
        verbose_name="Atravessa a Meia-Noite",
        help_text="Marcado automaticamente se o horário final for menor ou igual ao horário inicial."
    )
    percentual_meta = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0.00,
        verbose_name="Percentual de Distribuição da Meta (%)",
        help_text="Percentual da meta diária alocado para este turno. A soma dos turnos ativos deve dar 100.00% (ou 0.00% para distribuição igual)."
    )
    ordem_exibicao = models.PositiveIntegerField(
        default=1,
        verbose_name="Ordem de Exibição"
    )
    ativo = models.BooleanField(
        default=True,
        verbose_name="Ativo"
    )

    class Meta:
        verbose_name = "Turno de Produção"
        verbose_name_plural = "Turnos de Produção"
        ordering = ["ordem_exibicao", "horario_inicial"]

    def __str__(self):
        h_ini = self.horario_inicial.strftime("%H:%M") if self.horario_inicial else ""
        h_fim = self.horario_final.strftime("%H:%M") if self.horario_final else ""
        return f"{self.nome} ({h_ini} - {h_fim})"

    def save(self, *args, **kwargs):
        if self.horario_inicial and self.horario_final:
            self.atravessa_meia_noite = (self.horario_final <= self.horario_inicial)
        super().save(*args, **kwargs)

    def clean(self):
        from django.core.exceptions import ValidationError
        super().clean()
        if self.horario_inicial and self.horario_final:
            self.atravessa_meia_noite = (self.horario_final <= self.horario_inicial)

        if self.ativo:
            qs = ProductionShift.objects.filter(ativo=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            active_shifts = list(qs) + [self]
            custom_percents = [float(s.percentual_meta or 0) for s in active_shifts]
            total_percent = sum(custom_percents)
            if any(p > 0 for p in custom_percents):
                if abs(total_percent - 100.0) > 0.01:
                    raise ValidationError(
                        f"A soma dos percentuais dos turnos ativos deve ser 100.00% (soma atual: {total_percent:.2f}%)."
                    )


class ProductionMachineConfig(models.Model):
    machine = models.OneToOneField(
        Machine,
        on_delete=models.CASCADE,
        related_name="production_config",
        verbose_name="Máquina"
    )
    ordem_exibicao = models.PositiveIntegerField(
        default=0,
        verbose_name="Ordem de Exibição"
    )
    stale_limit_seconds = models.PositiveIntegerField(
        default=120,
        validators=[MinValueValidator(1)],
        verbose_name="Limite para Dado Desatualizado (segundos)",
        help_text="Tempo máximo em segundos sem atualização do Scada antes de considerar dado desatualizado."
    )
    produzindo_value = models.CharField(
        max_length=50,
        default="1",
        verbose_name="Valor Bruto que Indica Produzindo",
        help_text="Valor do XID de status que indica que a máquina está produzindo (ex: '1' ou 'true')."
    )
    xid_status_prensa = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Status da Prensa (Produzindo/Parada)"
    )
    xid_abertura = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Sinal de Abertura"
    )
    xid_motivo_parada_geral = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Motivo de Parada Geral"
    )

    class Meta:
        verbose_name = "Configuração de Máquina (Produção)"
        verbose_name_plural = "Configurações de Máquinas (Produção)"
        ordering = ["ordem_exibicao", "machine__nome"]
        constraints = [
            models.CheckConstraint(
                check=models.Q(stale_limit_seconds__gte=1),
                name="chk_prod_machine_stale_limit_gte_1"
            )
        ]

    def __str__(self):
        return f"Config. Produção: {self.machine.nome}"


class ProductionCavityConfig(models.Model):
    machine_config = models.ForeignKey(
        ProductionMachineConfig,
        on_delete=models.CASCADE,
        related_name="cavities",
        verbose_name="Configuração da Máquina"
    )
    nome = models.CharField(
        max_length=50,
        verbose_name="Nome da Cavidade",
        help_text="Ex: Cavidade 1, Cavidade A, Esquerda, etc."
    )
    ordem = models.PositiveIntegerField(
        default=1,
        verbose_name="Ordem de Exibição"
    )
    xid_matriz = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Matriz",
        help_text="Código da matriz/produto atualmente instalado, traduzido pelo catálogo canônico do SCADA."
    )
    xid_produto = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Prefixo do Lote do Bladder",
        help_text="Primeira parte do lote completo. Exemplo: no lote 6154 - 161046, este XID fornece 6154."
    )
    xid_lote_bladder = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Número do Lote do Bladder",
        help_text="Segunda parte do lote completo. Exemplo: no lote 6154 - 161046, este XID fornece 161046."
    )
    xid_producao = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Produção Atual"
    )
    meta_producao_manual = models.PositiveIntegerField(
        default=0,
        verbose_name="Meta Manual de Produção",
        help_text="Meta diária de produção cadastrada manualmente pelo PCP / Líder de Produção."
    )
    xid_meta = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Limite de Produção do Bladder (Scada)",
        help_text="Código XID no Scada que fornece o limite de vida produtiva do ciclo do bladder."
    )
    xid_motivo_parada = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Motivo de Parada da Cavidade"
    )
    xid_bla_real = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID BLA Real Instalado",
        help_text="Código BLA do bladder lido do SCADA na cavidade."
    )
    xid_motivo_troca_bladder = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID Motivo da Troca do Bladder",
        help_text="Código numérico (0 a 8) do motivo de troca do bladder."
    )

    class Meta:
        verbose_name = "Configuração de Cavidade"
        verbose_name_plural = "Configurações de Cavidades"
        ordering = ["ordem", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["machine_config", "nome"],
                name="uniq_prod_cavity_machine_nome"
            ),
            models.UniqueConstraint(
                fields=["machine_config", "ordem"],
                name="uniq_prod_cavity_machine_ordem"
            ),
        ]

    def __str__(self):
        return f"{self.machine_config.machine.nome} - {self.nome}"


class ProductionGlobalParameter(models.Model):
    nome = models.CharField(
        max_length=100,
        verbose_name="Nome do Parâmetro"
    )
    chave = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Chave Única",
        help_text="Identificador único no sistema (ex: pressao_vacuo, vapor_1_7, pressao_ar)."
    )
    xid = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID no Scada-LTS"
    )
    unidade = models.CharField(
        max_length=20,
        blank=True,
        null=True,
        verbose_name="Unidade de Medida (ex: bar, mmHg)"
    )
    ordem = models.PositiveIntegerField(
        default=0,
        verbose_name="Ordem de Exibição"
    )

    class Meta:
        verbose_name = "Parâmetro Global"
        verbose_name_plural = "Parâmetros Globais"
        ordering = ["ordem", "nome"]

    def __str__(self):
        return f"{self.nome} ({self.chave})"


class CaldeiraAnalysisSettings(models.Model):
    """Datas documentais da caldeira, distintas dos critérios da telemetria."""

    last_maintenance_date = models.DateField(null=True, blank=True, verbose_name="Última manutenção operacional")
    last_inspection_date = models.DateField(null=True, blank=True, verbose_name="Última inspeção NR-13")
    next_inspection_due = models.DateField(null=True, blank=True, verbose_name="Próxima inspeção conforme relatório do PH")
    operating_pressure_floor_bar = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        verbose_name="Pressão mínima operacional documentada (bar)",
        help_text="Preencher somente com valor aprovado no manual ou pelo profissional habilitado.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuração da análise da caldeira"
        verbose_name_plural = "Configurações da análise da caldeira"


class WhatsAppAlertRecipient(models.Model):
    nome = models.CharField(
        max_length=100,
        verbose_name="Nome do Destinatário"
    )
    telefone = models.CharField(
        max_length=30,
        verbose_name="Número de WhatsApp",
        help_text="Informe com DDD (ex: 31999999999 ou 5531999999999)."
    )
    ativo = models.BooleanField(
        default=True,
        verbose_name="Ativo"
    )
    criado_em = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )

    class Meta:
        verbose_name = "Destinatário de Alerta WhatsApp"
        verbose_name_plural = "Destinatários de Alerta WhatsApp"
        ordering = ["nome"]

    def __str__(self):
        return f"{self.nome} ({self.telefone})"

    @property
    def telefone_normalizado(self) -> str:
        nums = "".join(ch for ch in (self.telefone or "") if ch.isdigit())
        if len(nums) in (10, 11):
            nums = f"55{nums}"
        return nums


class ProductionShiftWhatsAppConfig(models.Model):
    """Destinatários do resumo de produção enviado após cada turno."""

    enabled = models.BooleanField(default=False, verbose_name="Envio automático habilitado")
    delay_minutes = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1)],
        verbose_name="Minutos após o fim do turno",
        help_text="A tarefa agendada verifica o fim do turno a cada minuto."
    )
    recipients = models.ManyToManyField(
        WhatsAppAlertRecipient, blank=True, verbose_name="Números de WhatsApp"
    )
    groups = models.ManyToManyField(
        WhatsAppGroup, blank=True, verbose_name="Grupos de WhatsApp"
    )

    class Meta:
        verbose_name = "Relatório de produção por WhatsApp"
        verbose_name_plural = "Relatório de produção por WhatsApp"

    def __str__(self):
        return "Relatório por turno"


class ProductionShiftWhatsAppDelivery(models.Model):
    """Uma tentativa identificável por turno e destino; respostas incertas não são repetidas."""

    STATUS_CHOICES = [
        ("PREPARANDO", "Preparando"), ("REPETIR", "Falha antes do envio; repetir"),
        ("EM_FILA", "Na fila"), ("AGUARDANDO", "Aguardando confirmação"),
        ("ENVIADO", "Aceito pelo WhatsApp"), ("ENTREGUE", "Entregue"),
        ("LIDO", "Lido"), ("INCERTO", "Resultado incerto"),
        ("FALHA", "Falha definitiva"),
    ]
    shift_start = models.DateTimeField()
    shift_end = models.DateTimeField()
    destination = models.CharField(max_length=100)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PREPARANDO")
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    message = models.TextField()
    detail = models.TextField(blank=True)
    whatsapp_message_id = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Envio do relatório de produção"
        verbose_name_plural = "Envios do relatório de produção"
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(
            fields=["shift_start", "destination"], name="uniq_prod_shift_whatsapp_destination"
        )]

    def __str__(self):
        return f"{self.shift_start:%d/%m/%Y %H:%M} → {self.destination}: {self.get_status_display()}"

    def clean(self):
        from django.core.exceptions import ValidationError
        super().clean()
        nums = "".join(ch for ch in (self.telefone or "") if ch.isdigit())
        if len(nums) < 10:
            raise ValidationError("O telefone deve conter pelo menos 10 dígitos (DDD + número).")


class ProductionGlobalAlarm(models.Model):
    ESTADO_CHOICES = [
        ("NORMAL", "Normal"),
        ("PENDENTE", "Pendente"),
        ("ALARME_ATIVO", "Alarme Ativo"),
        ("DESABILITADO", "Desabilitado"),
    ]

    INTERVALO_REPETICAO_CHOICES = [
        (1, "1 minuto"),
        (5, "5 minutos"),
        (10, "10 minutos"),
        (30, "30 minutos"),
    ]

    nome = models.CharField(
        max_length=100,
        verbose_name="Nome do Alarme"
    )
    chave = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Chave Única",
        help_text="Identificador único no sistema (ex: alarme_ar, alarme_vapor, alarme_vacuo)."
    )
    xid = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="XID no Scada-LTS"
    )
    descricao = models.TextField(
        blank=True,
        null=True,
        verbose_name="Descrição do Alarme"
    )
    unidade = models.CharField(
        max_length=20,
        blank=True,
        null=True,
        verbose_name="Unidade de Medida",
        help_text="Ex: bar, °C, litros, %, etc."
    )
    valor_minimo = models.FloatField(
        blank=True,
        null=True,
        verbose_name="Valor Mínimo Permitido"
    )
    valor_maximo = models.FloatField(
        blank=True,
        null=True,
        verbose_name="Valor Máximo Permitido"
    )
    delay_segundos = models.PositiveIntegerField(
        default=60,
        verbose_name="Delay antes do Alarme (segundos)",
        help_text="Tempo de permanência contínua fora da faixa antes de considerar alarme."
    )
    intervalo_repeticao_minutos = models.PositiveIntegerField(
        default=10,
        choices=INTERVALO_REPETICAO_CHOICES,
        verbose_name="Repetir enquanto estiver em alarme",
        help_text="Intervalo mínimo entre notificações enquanto o valor continuar fora da faixa."
    )
    destinatarios = models.ManyToManyField(
        WhatsAppAlertRecipient,
        blank=True,
        related_name="alarmes",
        verbose_name="Destinatários Individuais"
    )
    grupos = models.ManyToManyField(
        WhatsAppGroup,
        blank=True,
        related_name="alarmes_scada",
        verbose_name="Grupos de WhatsApp"
    )
    habilitado = models.BooleanField(
        default=True,
        verbose_name="Habilitado"
    )
    notificar_normalizacao = models.BooleanField(
        default=True,
        verbose_name="Notificar Retorno ao Normal"
    )
    ordem = models.PositiveIntegerField(
        default=0,
        verbose_name="Ordem de Exibição"
    )

    # Campos de persistência de estado (máquina de estados idempotente)
    estado_atual = models.CharField(
        max_length=20,
        choices=ESTADO_CHOICES,
        default="NORMAL",
        verbose_name="Estado Atual"
    )
    inicio_fora_faixa = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Início Fora da Faixa"
    )
    ultima_leitura_valor = models.FloatField(
        null=True,
        blank=True,
        verbose_name="Última Leitura Válida"
    )
    ultima_leitura_timestamp = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Data/Hora da Última Leitura"
    )
    ultimo_alerta_enviado_em = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Último Alerta Enviado Em"
    )
    alerta_inicial_enviado = models.BooleanField(
        default=False,
        verbose_name="Alerta Inicial Enviado"
    )
    ultima_normalizacao_em = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Última Normalização Em"
    )

    class Meta:
        verbose_name = "Alarme Global"
        verbose_name_plural = "Alarmes Globais"
        ordering = ["ordem", "nome"]

    def __str__(self):
        return f"{self.nome} ({self.chave})"

    def clean(self):
        from django.core.exceptions import ValidationError
        super().clean()
        if self.valor_minimo is not None and self.valor_maximo is not None:
            if self.valor_minimo >= self.valor_maximo:
                raise ValidationError("O valor mínimo deve ser estritamente menor que o valor máximo.")
        if not self.habilitado and self.estado_atual != "DESABILITADO":
            self.estado_atual = "DESABILITADO"
            self.inicio_fora_faixa = None
            self.alerta_inicial_enviado = False
        elif self.habilitado and self.estado_atual == "DESABILITADO":
            self.estado_atual = "NORMAL"
            self.inicio_fora_faixa = None
            self.alerta_inicial_enviado = False

    @property
    def faixa_formatada(self) -> str:
        u = f" {self.unidade}" if self.unidade else ""
        if self.valor_minimo is not None and self.valor_maximo is not None:
            return f"{self.valor_minimo:.1f} a {self.valor_maximo:.1f}{u}"
        elif self.valor_minimo is not None:
            return f"mínimo {self.valor_minimo:.1f}{u}"
        elif self.valor_maximo is not None:
            return f"máximo {self.valor_maximo:.1f}{u}"
        return "Não configurada"


class ProductionMachineState(models.Model):
    machine_config = models.OneToOneField(
        ProductionMachineConfig,
        on_delete=models.CASCADE,
        related_name="state",
        verbose_name="Configuração da Máquina"
    )
    estado_atual = models.CharField(
        max_length=30,
        default="SEM_COMUNICACAO",
        verbose_name="Estado Atual"
    )
    inicio_estado_atual = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Início do Estado Atual"
    )
    ultima_leitura_scada = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Última Leitura Scada"
    )
    ultimo_timestamp_scada = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Último Timestamp Scada (ms)"
    )
    ultimo_valor_status = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        verbose_name="Último Valor Bruto de Status"
    )
    motivo_atual = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        verbose_name="Motivo Atual"
    )
    sem_comunicacao = models.BooleanField(
        default=False,
        verbose_name="Sem Comunicação"
    )
    dado_desatualizado = models.BooleanField(
        default=False,
        verbose_name="Dado Desatualizado"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Atualizado em"
    )

    class Meta:
        verbose_name = "Estado Atual da Máquina"
        verbose_name_plural = "Estados Atuais das Máquinas"

    def __str__(self):
        return f"Estado {self.machine_config.machine.nome}: {self.estado_atual}"


class ProductionDowntimeEvent(models.Model):
    machine_config = models.ForeignKey(
        ProductionMachineConfig,
        on_delete=models.CASCADE,
        related_name="downtime_events",
        verbose_name="Configuração da Máquina"
    )
    inicio = models.DateTimeField(
        verbose_name="Início da Parada"
    )
    fim = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Fim da Parada"
    )
    duracao_segundos = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Duração (segundos)"
    )
    motivo_geral = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        verbose_name="Motivo Geral de Parada"
    )
    snapshot_valor_status = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        verbose_name="Snapshot Valor Status"
    )
    timestamp_inicial_scada = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Timestamp Inicial Scada (ms)"
    )
    timestamp_final_scada = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Timestamp Final Scada (ms)"
    )
    origem = models.CharField(
        max_length=50,
        default="SCADA",
        verbose_name="Origem do Registro"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Atualizado em"
    )

    class Meta:
        verbose_name = "Evento de Parada de Produção"
        verbose_name_plural = "Eventos de Parada de Produção"
        ordering = ["-inicio"]
        indexes = [
            models.Index(fields=["machine_config", "inicio"]),
            models.Index(fields=["inicio"]),
            models.Index(fields=["fim"]),
        ]

    def __str__(self):
        status_str = f"até {self.fim.strftime('%d/%m %H:%M')}" if self.fim else "(Em andamento)"
        return f"Parada {self.machine_config.machine.nome} em {self.inicio.strftime('%d/%m %H:%M')} {status_str}"


class ProductionCavityMatrixHistory(models.Model):
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="matrix_history",
        verbose_name="Configuração da Cavidade"
    )
    matrix_value = models.CharField(
        max_length=100,
        verbose_name="Valor da Matriz"
    )
    started_at = models.DateTimeField(
        verbose_name="Data/Hora Inicial"
    )
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Data/Hora Final"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Atualizado em"
    )

    class Meta:
        verbose_name = "Histórico de Matriz de Cavidade"
        verbose_name_plural = "Históricos de Matrizes de Cavidades"
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["cavity_config", "started_at"]),
            models.Index(fields=["started_at"]),
            models.Index(fields=["ended_at"]),
        ]

    def __str__(self):
        status_str = f"até {self.ended_at.strftime('%d/%m %H:%M')}" if self.ended_at else "(Em uso)"
        return f"Matriz {self.matrix_value} em {self.cavity_config} desde {self.started_at.strftime('%d/%m %H:%M')} {status_str}"


class ProductionMachineStateInterval(models.Model):
    STATE_CHOICES = [
        ("PRODUZINDO", "Produzindo"),
        ("PARADA", "Parada"),
        ("SEM_COMUNICACAO", "Sem comunicação"),
    ]

    machine_config = models.ForeignKey(
        ProductionMachineConfig,
        on_delete=models.CASCADE,
        related_name="state_intervals",
        verbose_name="Configuração da Máquina"
    )
    state = models.CharField(
        max_length=30,
        choices=STATE_CHOICES,
        verbose_name="Estado"
    )
    started_at = models.DateTimeField(
        verbose_name="Data/Hora Inicial"
    )
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Data/Hora Final"
    )
    status_raw_value = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        verbose_name="Valor Bruto de Status"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Atualizado em"
    )

    class Meta:
        verbose_name = "Intervalo de Estado da Máquina"
        verbose_name_plural = "Intervalos de Estados das Máquinas"
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["machine_config", "started_at"]),
            models.Index(fields=["state", "started_at"]),
            models.Index(fields=["ended_at"]),
        ]

class ProductionCavityState(models.Model):
    CAVITY_STATE_CHOICES = [
        ("NORMAL", "Normal"),
        ("PARADA", "Parada"),
        ("INDETERMINADO", "Indeterminado"),
    ]

    cavity_config = models.OneToOneField(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="state",
        verbose_name="Configuração da Cavidade"
    )
    estado_atual = models.CharField(
        max_length=50,
        choices=CAVITY_STATE_CHOICES,
        default="NORMAL",
        verbose_name="Estado Atual"
    )
    inicio_estado_atual = models.DateTimeField(
        default=timezone.now,
        verbose_name="Início do Estado Atual"
    )
    ultimo_motivo = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="Último Motivo Registrado"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Atualizado em"
    )

    class Meta:
        verbose_name = "Estado Atual da Cavidade"
        verbose_name_plural = "Estados Atuais das Cavidades"

    def __str__(self):
        return f"Estado {self.cavity_config.nome} ({self.cavity_config.machine_config.machine.nome}): {self.estado_atual}"


class ProductionCavityDowntimeEvent(models.Model):
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="downtime_events",
        verbose_name="Configuração da Cavidade"
    )
    inicio = models.DateTimeField(
        verbose_name="Início da Parada"
    )
    fim = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Fim da Parada"
    )
    duracao_segundos = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Duração (segundos)"
    )
    motivo_parada = models.CharField(
        max_length=255,
        verbose_name="Motivo da Parada"
    )
    snapshot_valor_motivo = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Snapshot Valor do Motivo"
    )
    timestamp_inicial_scada = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Timestamp Inicial Scada (ms)"
    )
    timestamp_final_scada = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Timestamp Final Scada (ms)"
    )
    origem = models.CharField(
        max_length=50,
        default="SCADA",
        verbose_name="Origem do Registro"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Criado em"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Atualizado em"
    )

    class Meta:
        verbose_name = "Evento de Parada por Cavidade"
        verbose_name_plural = "Eventos de Parada por Cavidade"
        ordering = ["-inicio"]
        indexes = [
            models.Index(fields=["cavity_config", "inicio"]),
            models.Index(fields=["cavity_config", "fim"]),
        ]

    def __str__(self):
        status_str = f"até {self.fim.strftime('%d/%m %H:%M')}" if self.fim else "(Em andamento)"
        return f"Parada Cavidade {self.cavity_config.nome} em {self.inicio.strftime('%d/%m %H:%M')} {status_str}"


class ProductionRateAggregate(models.Model):
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="rate_aggregates",
        verbose_name="Configuração de Cavidade"
    )
    produto = models.CharField(max_length=100, null=True, blank=True, verbose_name="Produto")
    matriz = models.CharField(max_length=100, null=True, blank=True, verbose_name="Matriz")
    inicio_intervalo = models.DateTimeField(verbose_name="Início do Intervalo")
    fim_intervalo = models.DateTimeField(verbose_name="Fim do Intervalo")
    minutos_produzindo = models.PositiveIntegerField(verbose_name="Minutos Produzindo")
    quantidade_produzida = models.PositiveIntegerField(verbose_name="Quantidade Produzida")
    taxa_pneus_hora = models.DecimalField(max_digits=7, decimal_places=2, verbose_name="Taxa (Pneus/Hora)")
    quantidade_amostras = models.PositiveIntegerField(default=1, verbose_name="Quantidade de Amostras")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Criado em")

    class Meta:
        verbose_name = "Agregado de Taxa de Produção"
        verbose_name_plural = "Agregados de Taxa de Produção"
        ordering = ["-inicio_intervalo"]
        indexes = [
            models.Index(fields=["cavity_config", "produto", "matriz"]),
            models.Index(fields=["inicio_intervalo"]),
        ]

    def __str__(self):
        return f"{self.cavity_config.nome} ({self.produto or 'S/P'}): {self.taxa_pneus_hora} pneus/h ({self.inicio_intervalo.strftime('%d/%m %H:%M')})"


class ProductionParameterConfig(models.Model):
    nome = models.CharField(max_length=100, verbose_name="Nome do Parâmetro")
    chave = models.CharField(max_length=50, verbose_name="Chave Única")
    xid = models.CharField(max_length=50, verbose_name="XID Scada")
    unidade = models.CharField(max_length=20, default="°C", verbose_name="Unidade de Medida")
    ordem = models.PositiveIntegerField(default=1, verbose_name="Ordem de Exibição")

    machine_config = models.ForeignKey(
        ProductionMachineConfig,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="parameter_configs",
        verbose_name="Prensa / Máquina"
    )
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="parameter_configs",
        verbose_name="Cavidade"
    )

    limite_minimo = models.FloatField(null=True, blank=True, verbose_name="Limite Mínimo")
    limite_maximo = models.FloatField(null=True, blank=True, verbose_name="Limite Máximo")
    tolerancia_segundos = models.PositiveIntegerField(default=0, verbose_name="Tolerância (Segundos)")
    histerese = models.FloatField(default=0.0, verbose_name="Histerese de Retorno")
    ativo = models.BooleanField(default=True, verbose_name="Ativo")
    stale_limit_seconds = models.PositiveIntegerField(default=120, verbose_name="Limite Stale (Segundos)")

    class Meta:
        verbose_name = "Configuração de Parâmetro de Processo"
        verbose_name_plural = "Configurações de Parâmetros de Processo"
        ordering = ["ordem", "nome"]

    def __str__(self):
        target = self.cavity_config.nome if self.cavity_config else (self.machine_config.machine.nome if self.machine_config else "Global")
        return f"{self.nome} ({target}) [{self.limite_minimo or '-'} ~ {self.limite_maximo or '-'}{self.unidade}]"


class ProductionParameterAnomalyEvent(models.Model):
    parameter_config = models.ForeignKey(
        ProductionParameterConfig,
        on_delete=models.CASCADE,
        related_name="anomaly_events",
        verbose_name="Parâmetro"
    )
    machine_config = models.ForeignKey(
        ProductionMachineConfig,
        on_delete=models.CASCADE,
        related_name="anomaly_events",
        verbose_name="Máquina"
    )
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="anomaly_events",
        verbose_name="Cavidade"
    )
    inicio = models.DateTimeField(verbose_name="Início da Anomalia")
    inicio_fora_faixa = models.DateTimeField(null=True, blank=True, verbose_name="Início Fora da Faixa")
    fim = models.DateTimeField(null=True, blank=True, verbose_name="Fim da Anomalia")
    duracao_segundos = models.PositiveIntegerField(default=0, verbose_name="Duração (Segundos)")

    menor_valor = models.FloatField(verbose_name="Menor Valor Registrado")
    maior_valor = models.FloatField(verbose_name="Maior Valor Registrado")
    ultimo_valor = models.FloatField(verbose_name="Último Valor Registrado")
    tipo_limite = models.CharField(max_length=10, choices=[("MINIMO", "Mínimo Violado"), ("MAXIMO", "Máximo Violado")], verbose_name="Tipo de Limite")

    produto_snapshot = models.CharField(max_length=100, null=True, blank=True, verbose_name="Produto (Snapshot)")
    matriz_snapshot = models.CharField(max_length=100, null=True, blank=True, verbose_name="Matriz (Snapshot)")
    lote_snapshot = models.CharField(max_length=100, null=True, blank=True, verbose_name="Lote (Snapshot)")
    downtime_event = models.ForeignKey(
        ProductionDowntimeEvent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="anomaly_events",
        verbose_name="Evento de Parada Relacionado"
    )

    class Meta:
        verbose_name = "Evento de Anomalia de Parâmetro"
        verbose_name_plural = "Eventos de Anomalias de Parâmetros"
        ordering = ["-inicio"]
        indexes = [
            models.Index(fields=["parameter_config", "inicio"]),
            models.Index(fields=["parameter_config", "fim"]),
        ]

    def __str__(self):
        status_str = f"até {self.fim.strftime('%d/%m %H:%M')}" if self.fim else "(Em andamento)"
        return f"Anomalia {self.parameter_config.nome} ({self.tipo_limite}) em {self.inicio.strftime('%d/%m %H:%M')} {status_str}"


# ==============================================================================
# MODELS NÃO GERENCIADOS DO SCADA-LTS (managed=False)

# Roteados exclusivamente para o alias 'scada' (somente leitura).
# Nenhuma migration é gerada para estes modelos.
# ==============================================================================

class BandaPointConfig(models.Model):
    key = models.CharField(max_length=40, unique=True)
    xid = models.CharField(max_length=100)
    label = models.CharField(max_length=120)
    unit = models.CharField(max_length=20, blank=True)
    decimals = models.PositiveSmallIntegerField(default=2)
    valid_min = models.FloatField(null=True, blank=True)
    valid_max = models.FloatField(null=True, blank=True)
    max_age_seconds = models.PositiveIntegerField(default=120)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["key"]

    def clean(self):
        from django.core.exceptions import ValidationError
        if not self.xid or not self.xid.strip():
            raise ValidationError("Informe um XID válido.")
        if self.decimals > 8 or self.max_age_seconds < 1:
            raise ValidationError("Precisão ou validade fora do intervalo permitido.")
        if self.valid_min is not None and self.valid_max is not None and self.valid_min >= self.valid_max:
            raise ValidationError("O limite mínimo deve ser menor que o máximo.")


class BandaSettings(models.Model):
    # Destinatários abaixo são campos legados; a migração 0033 os copia para BandaAlertRoute.
    DESTINATION_CHOICES = [("group", "Grupo"), ("number", "Número individual")]
    minimum_roll_m = models.FloatField(default=100)
    minimum_speed_m_min = models.FloatField(default=0.1)
    ph_reference = models.FloatField(default=7.0)
    ph_min = models.FloatField(null=True, blank=True)
    ph_max = models.FloatField(null=True, blank=True)
    ph_limits_approved = models.BooleanField(default=False)
    stop_group = models.ForeignKey(WhatsAppGroup, null=True, blank=True, on_delete=models.PROTECT, related_name="banda_stop_settings")
    nonconformity_group = models.ForeignKey(WhatsAppGroup, null=True, blank=True, on_delete=models.PROTECT, related_name="banda_nonconformity_settings")
    stop_destination_type = models.CharField(max_length=6, choices=DESTINATION_CHOICES, default="group")
    stop_recipient = models.ForeignKey(WhatsAppAlertRecipient, null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="banda_stop_settings")
    nonconformity_destination_type = models.CharField(max_length=6, choices=DESTINATION_CHOICES, default="group")
    nonconformity_recipient = models.ForeignKey(WhatsAppAlertRecipient, null=True, blank=True, on_delete=models.PROTECT,
                                               related_name="banda_nonconformity_settings")
    whatsapp_enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.minimum_roll_m <= 0 or self.minimum_speed_m_min <= 0:
            raise ValidationError("Limiares de rolo e velocidade devem ser positivos.")
        if self.ph_limits_approved and (self.ph_min is None or self.ph_max is None or self.ph_min >= self.ph_max):
            raise ValidationError("Informe uma faixa de pH válida antes da aprovação.")


class BandaAlertRoute(models.Model):
    KIND_CHOICES = [("stop", "Parada Prolongada"), ("nonconformity", "Possível Não Conformidade")]
    kind = models.CharField(max_length=30, choices=KIND_CHOICES, unique=True, verbose_name="Alerta")
    enabled = models.BooleanField(default=False, verbose_name="Habilitar envios reais")
    recipients = models.ManyToManyField(WhatsAppAlertRecipient, blank=True, related_name="banda_alert_routes",
                                        verbose_name="Destinatários Individuais")
    groups = models.ManyToManyField(WhatsAppGroup, blank=True, related_name="banda_alert_routes",
                                    verbose_name="Grupos de WhatsApp")

    class Meta:
        verbose_name = "Envio de alerta da Banda de Rodagem 2"
        verbose_name_plural = "Envios de alertas da Banda de Rodagem 2"
        ordering = ["kind"]

    def __str__(self):
        return self.get_kind_display()

    def destinations(self):
        numbers = (recipient.telefone_normalizado for recipient in self.recipients.all() if recipient.ativo)
        groups = (group.jid for group in self.groups.all() if group.is_active and group.jid.endswith("@g.us"))
        return list(dict.fromkeys([number for number in numbers if number.startswith("55") and
                                   len(number) in (12, 13) and number.isdigit()] + list(groups)))


class BandaSettingsAudit(models.Model):
    author = models.ForeignKey(User, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at"]


class BandaModel(models.Model):
    code = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=80)
    is_test = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    thickness_nominal = models.FloatField(null=True, blank=True)
    thickness_min = models.FloatField(null=True, blank=True)
    thickness_max = models.FloatField(null=True, blank=True)
    speed_nominal = models.FloatField(null=True, blank=True)
    speed_min = models.FloatField(null=True, blank=True)
    speed_max = models.FloatField(null=True, blank=True)
    temperature_min = models.FloatField(null=True, blank=True)
    temperature_max = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} — {self.name}"

    def clean(self):
        from django.core.exceptions import ValidationError
        for low, high in ((self.thickness_min, self.thickness_max), (self.speed_min, self.speed_max),
                          (self.temperature_min, self.temperature_max)):
            if low is not None and high is not None and low >= high:
                raise ValidationError("O limite mínimo do modelo deve ser menor que o máximo.")


class BandaRoll(models.Model):
    reset_source_id = models.BigIntegerField(unique=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(db_index=True)
    shift_name = models.CharField(max_length=50, blank=True)
    final_m = models.FloatField()
    classification = models.CharField(max_length=20, choices=[("complete", "Completo"), ("discarded", "Ciclo curto"), ("uncertain", "Indeterminado")])
    model_code = models.PositiveIntegerField(null=True, blank=True)
    model_name = models.CharField(max_length=80, blank=True)
    model_changed = models.BooleanField(default=False)
    metrics = models.JSONField(default=dict)
    data_quality = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-completed_at"]


class BandaCheckpoint(models.Model):
    key = models.CharField(max_length=40, unique=True)
    last_source_id = models.BigIntegerField(default=0)
    last_value = models.FloatField(null=True, blank=True)
    last_ts = models.BigIntegerField(null=True, blank=True)
    state = models.JSONField(default=dict)


class BandaOccurrence(models.Model):
    kind = models.CharField(max_length=30)
    source_id = models.BigIntegerField()
    occurred_at = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=20, default="not_sent")
    group_jid = models.CharField(max_length=100, blank=True)
    destination = models.CharField(max_length=100, blank=True)
    message_id = models.CharField(max_length=80, blank=True, unique=True, null=True)
    send_attempts = models.PositiveSmallIntegerField(default=0)
    last_send_at = models.DateTimeField(null=True, blank=True)
    last_status_check_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True)
    delivery_prepared = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "source_id"], name="banda_occurrence_source_unique")]
        ordering = ["-occurred_at"]

    @property
    def destination_display(self):
        if self.delivery_prepared:
            destinations = [item.destination for item in self.deliveries.all()]
            return ", ".join(destinations) if destinations else ""
        return self.destination or self.group_jid

    @property
    def status_label(self):
        return {"pending": "Pendente", "queued": "Enfileirado", "sent": "Enviado",
                "delivered": "Entregue", "retry": "Falha temporária", "failed": "Falha definitiva",
                "expired": "Expirado", "not_sent": "Não enviado", "uncertain": "Resultado indeterminado",
                "partial": "Envio parcial"}.get(self.status, self.status)


class BandaOccurrenceDelivery(models.Model):
    occurrence = models.ForeignKey(BandaOccurrence, on_delete=models.PROTECT, related_name="deliveries")
    destination = models.CharField(max_length=100)
    status = models.CharField(max_length=20, default="pending")
    message_id = models.CharField(max_length=80, unique=True, null=True, blank=True)
    send_attempts = models.PositiveSmallIntegerField(default=0)
    last_send_at = models.DateTimeField(null=True, blank=True)
    last_status_check_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["occurrence", "destination"], name="banda_delivery_destination_unique")]
        ordering = ["id"]

    @property
    def status_label(self):
        return {"pending": "Pendente", "queued": "Enfileirado", "sent": "Enviado",
                "delivered": "Entregue", "retry": "Falha temporária", "failed": "Falha definitiva",
                "expired": "Expirado", "uncertain": "Resultado indeterminado"}.get(self.status, self.status)


class BandaInvestigation(models.Model):
    occurrence = models.ForeignKey(BandaOccurrence, on_delete=models.PROTECT, related_name="investigations")
    author = models.ForeignKey(User, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    result = models.CharField(max_length=30, choices=[("pending", "Pendente"), ("confirmed", "Confirmada"), ("not_confirmed", "Não confirmada"), ("inconclusive", "Inconclusiva")])
    note = models.TextField()

    class Meta:
        ordering = ["-created_at"]


class ScadaDataPoint(models.Model):
    id = models.AutoField(primary_key=True)
    xid = models.CharField(max_length=50, unique=True)
    data_source_id = models.IntegerField(db_column="dataSourceId")
    point_name = models.CharField(max_length=250, db_column="pointName", null=True, blank=True)
    plc_alarm_level = models.IntegerField(db_column="plcAlarmLevel", null=True, blank=True)

    class Meta:
        managed = False
        db_table = "datapoints"
        verbose_name = "Scada Data Point"
        verbose_name_plural = "Scada Data Points"

    def __str__(self):
        return f"{self.xid} (ID: {self.id})"


class ScadaPointValue(models.Model):
    id = models.BigAutoField(primary_key=True)
    data_point = models.ForeignKey(
        ScadaDataPoint,
        db_column="dataPointId",
        on_delete=models.DO_NOTHING,
        related_name="values"
    )
    data_type = models.IntegerField(db_column="dataType")
    point_value = models.FloatField(db_column="pointValue", null=True, blank=True)
    ts = models.BigIntegerField()

    class Meta:
        managed = False
        db_table = "pointvalues"
        verbose_name = "Scada Point Value"
        verbose_name_plural = "Scada Point Values"
        indexes = [
            models.Index(fields=["data_point", "ts"], name="pointValuesIdx2"),
        ]

    def __str__(self):
        return f"DP {self.data_point_id} @ {self.ts}: {self.point_value}"


class ScadaPointValueAnnotation(models.Model):
    point_value = models.OneToOneField(
        ScadaPointValue,
        db_column="pointValueId",
        primary_key=True,
        on_delete=models.DO_NOTHING,
        related_name="annotation"
    )
    text_point_value_short = models.CharField(
        max_length=128,
        db_column="textPointValueShort",
        null=True,
        blank=True
    )
    text_point_value_long = models.TextField(
        db_column="textPointValueLong",
        null=True,
        blank=True
    )

    class Meta:
        managed = False
        db_table = "pointvalueannotations"
        verbose_name = "Scada Point Value Annotation"
        verbose_name_plural = "Scada Point Value Annotations"

    def __str__(self):
        return self.text_point_value_short or self.text_point_value_long or f"Annotation #{self.point_value_id}"


class ProductionCycle(models.Model):
    CLOSE_REASONS = [
        ("RESET_CONTADOR", "Reset de Contador Scada"),
        ("TROCA_MATRIZ", "Troca de Matriz"),
        ("TROCA_BLADDER", "Troca de Bladder"),
        ("FIM_TURNO", "Fechamento de Turno"),
        ("MANUAL", "Encerramento Manual"),
    ]
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="cycles",
        verbose_name="Cavidade"
    )
    matriz = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Matriz"
    )
    produto = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Produto"
    )
    lote_bladder = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Lote do Bladder"
    )
    started_at = models.DateTimeField(
        verbose_name="Início do Ciclo"
    )
    ended_at = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name="Fim do Ciclo"
    )
    initial_counter = models.PositiveIntegerField(
        default=0,
        verbose_name="Contador Inicial"
    )
    final_counter = models.PositiveIntegerField(
        blank=True,
        null=True,
        verbose_name="Contador Final"
    )
    quantity_produced = models.PositiveIntegerField(
        default=0,
        verbose_name="Quantidade Produzida no Ciclo"
    )
    close_reason = models.CharField(
        max_length=30,
        choices=CLOSE_REASONS,
        blank=True,
        null=True,
        verbose_name="Motivo do Fechamento"
    )
    last_scada_ts = models.BigIntegerField(
        blank=True,
        null=True,
        verbose_name="Último Timestamp Scada (ms)"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ciclo de Produção da Cavidade"
        verbose_name_plural = "Ciclos de Produção de Cavidades"
        ordering = ["-started_at"]

    def __str__(self):
        return f"Ciclo {self.cavity_config.nome} ({self.matriz or 'S/M'}) - {self.started_at.strftime('%d/%m/%Y %H:%M') if self.started_at else ''}"


class ProductionShiftAccumulated(models.Model):
    date = models.DateField(
        verbose_name="Data do Turno"
    )
    shift = models.ForeignKey(
        ProductionShift,
        on_delete=models.CASCADE,
        related_name="accumulated_records",
        verbose_name="Turno"
    )
    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="shift_accumulated",
        verbose_name="Cavidade"
    )
    matriz = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Última Matriz"
    )
    produto = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Último Produto"
    )
    quantity_accumulated = models.PositiveIntegerField(
        default=0,
        verbose_name="Quantidade Acumulada no Turno"
    )
    last_scada_counter = models.PositiveIntegerField(
        default=0,
        verbose_name="Último Contador Lido do Scada"
    )
    last_scada_ts = models.BigIntegerField(
        blank=True,
        null=True,
        verbose_name="Último Timestamp Scada (ms)"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Acúmulo de Produção no Turno"
        verbose_name_plural = "Acúmulos de Produção nos Turnos"
        constraints = [
            models.UniqueConstraint(
                fields=["date", "shift", "cavity_config"],
                name="uniq_prod_shift_accumulated_date_shift_cavity"
            )
        ]

    def __str__(self):
        return f"{self.date} [{self.shift.nome}] {self.cavity_config.nome}: {self.quantity_accumulated} pneus"


class ProductionCavityCounterCursor(models.Model):
    """Última leitura do contador, preservada entre turnos e reinícios do coletor."""

    cavity_config = models.OneToOneField(
        ProductionCavityConfig, on_delete=models.CASCADE, related_name="production_counter_cursor"
    )
    last_counter = models.PositiveIntegerField()
    last_scada_ts = models.BigIntegerField()
    last_model_key = models.CharField(max_length=100, default="unknown")
    initialized_at = models.DateTimeField()
    last_observed_at = models.DateTimeField()

    class Meta:
        verbose_name = "Cursor de produção da cavidade"
        verbose_name_plural = "Cursores de produção das cavidades"


class ProductionModelIncrement(models.Model):
    """Quantidade imutável atribuída ao modelo observado em uma leitura do contador."""

    SOURCE_CHOICES = [
        ("LOCAL", "Matriz instalada localmente"),
        ("SCADA", "Matriz identificada pelo SCADA"),
        ("ASSUMED", "Última matriz confirmada na leitura"),
        ("UNKNOWN", "Modelo não informado"),
        ("TRANSITION", "Troca entre leituras"),
    ]

    cavity_config = models.ForeignKey(
        ProductionCavityConfig, on_delete=models.CASCADE, related_name="model_increments"
    )
    shift = models.ForeignKey(ProductionShift, on_delete=models.PROTECT, null=True, blank=True)
    shift_started_at = models.DateTimeField(db_index=True)
    observed_at = models.DateTimeField(db_index=True)
    recorded_at = models.DateTimeField(default=timezone.now)
    scada_ts = models.BigIntegerField()
    counter_before = models.PositiveIntegerField()
    counter_after = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    matrix_catalog = models.ForeignKey(
        "ProductionMatrixCatalog", on_delete=models.SET_NULL, null=True, blank=True
    )
    model_key = models.CharField(max_length=100)
    model_name = models.CharField(max_length=150)
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES)
    raw_matrix = models.CharField(max_length=100, blank=True)

    class Meta:
        verbose_name = "Incremento de produção por modelo"
        verbose_name_plural = "Incrementos de produção por modelo"
        ordering = ["-observed_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["cavity_config", "scada_ts"], name="uniq_prod_model_increment_cavity_ts"
            ),
        ]

    def __str__(self):
        return f"{self.cavity_config}: +{self.quantity} {self.model_name}"


class ProductionMatrixSize(models.Model):
    medida = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Medida / Tamanho",
        help_text="Ex: 90/90-18, 2.75-18, 24X8-12."
    )
    medida_normalizada = models.CharField(
        max_length=50,
        db_index=True,
        verbose_name="Medida Normalizada",
        help_text="Formato padronizado sem espaços adicionais e com remoção de zeros desnecessários."
    )
    ativo = models.BooleanField(
        default=True,
        verbose_name="Ativo"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Medida de Matriz"
        verbose_name_plural = "Medidas de Matrizes"
        ordering = ["medida"]

    def __str__(self):
        return self.medida


class ProductionBladder(models.Model):
    codigo_bladder = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Código do Bladder",
        help_text="Ex: BLA001, BLA002, etc."
    )
    descricao = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        verbose_name="Descrição / Especificação"
    )
    medidas = models.ManyToManyField(
        ProductionMatrixSize,
        related_name="bladders",
        blank=True,
        verbose_name="Medidas Compatíveis"
    )
    ativo = models.BooleanField(
        default=True,
        verbose_name="Ativo"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Código de Bladder"
        verbose_name_plural = "Códigos de Bladders"
        ordering = ["codigo_bladder"]

    def __str__(self):
        return f"{self.codigo_bladder} ({self.descricao or 'Sem descrição'})"


class ProductionBladderChangeReason(models.IntegerChoices):
    NENHUM = 0, "Nenhum / Não informado"
    VAZAMENTO = 1, "Vazamento"
    BLADDER_ESTOUROU = 2, "Bladder estourou"
    DEFORMACAO_BLADDER = 3, "Deformação no bladder"
    TROCA_MATRIZ = 4, "Troca de matriz"
    PROBLEMAS_DIMENSIONAIS = 5, "Problemas dimensionais"
    CONTAMINACAO = 6, "Contaminação"
    DESGASTE_NATURAL = 7, "Desgaste natural"
    OUTROS = 8, "Outros"


class ProductionBladderUsage(models.Model):
    STATUS_CHOICES = [
        ("EM_USO", "Em Uso"),
        ("FINALIZADO", "Finalizado"),
    ]

    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="bladder_usages",
        verbose_name="Cavidade"
    )
    machine_name_snapshot = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Prensa / Máquina (Snapshot)"
    )
    cavity_name_snapshot = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Cavidade (Snapshot)"
    )
    codigo_bla_real = models.CharField(
        max_length=50,
        db_index=True,
        verbose_name="Código BLA Real",
        help_text="Código normalizado do BLA (ex: BLA003)."
    )
    raw_bla_value = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Valor Bruto do BLA Lido"
    )
    lote_prefixo = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Prefixo do Lote"
    )
    lote_numero = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Número do Lote"
    )
    lote_completo_snapshot = models.CharField(
        max_length=100,
        db_index=True,
        verbose_name="Lote Completo (Snapshot)"
    )
    started_at = models.DateTimeField(
        db_index=True,
        verbose_name="Data/Hora de Início"
    )
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data/Hora Final"
    )
    timestamp_scada_inicio = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Timestamp SCADA Início (ms)"
    )
    timestamp_scada_fim = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Timestamp SCADA Fim (ms)"
    )
    passadas_acumuladas = models.PositiveIntegerField(
        default=0,
        verbose_name="Passadas Acumuladas"
    )
    limite_vida_snapshot = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Limite de Vida (Snapshot)"
    )
    motivo_troca = models.IntegerField(
        choices=ProductionBladderChangeReason.choices,
        default=ProductionBladderChangeReason.NENHUM,
        verbose_name="Motivo da Troca"
    )
    motivo_troca_raw = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Código Bruto do Motivo"
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="EM_USO",
        db_index=True,
        verbose_name="Status da Utilização"
    )
    last_scada_counter = models.PositiveIntegerField(
        default=0,
        verbose_name="Último Contador Lido"
    )
    last_scada_ts = models.BigIntegerField(
        null=True,
        blank=True,
        verbose_name="Último Timestamp Scada (ms)"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Criado em")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Atualizado em")

    class Meta:
        verbose_name = "Utilização de Bladder"
        verbose_name_plural = "Utilizações de Bladders"
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["cavity_config", "status"]),
            models.Index(fields=["codigo_bla_real", "lote_completo_snapshot"]),
            models.Index(fields=["started_at"]),
            models.Index(fields=["ended_at"]),
        ]

    def __str__(self):
        return f"{self.codigo_bla_real} ({self.lote_completo_snapshot}) em {self.cavity_config} - {self.passadas_acumuladas} passadas [{self.status}]"


class ProductionBladderSetupMismatchEvent(models.Model):
    """
    Registra ocorrências e auditoria de incompatibilidade entre a Matriz instalada
    e o Bladder real em operação na cavidade.
    Permite mensurar quantas passadas foram produzidas sob divergência de setup para controle de qualidade.
    """
    STATUS_CHOICES = [
        ("EM_ABERTO", "Em Aberto"),
        ("FINALIZADO", "Finalizado"),
    ]

    cavity_config = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.CASCADE,
        related_name="setup_mismatch_events",
        verbose_name="Cavidade"
    )
    machine_name_snapshot = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Prensa / Máquina (Snapshot)"
    )
    cavity_name_snapshot = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Cavidade (Snapshot)"
    )
    matriz_instalada_raw = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Código da Matriz Lida"
    )
    matriz_nome_snapshot = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        verbose_name="Nome da Matriz (Snapshot)"
    )
    codigo_bla_instalado = models.CharField(
        max_length=50,
        db_index=True,
        verbose_name="Código BLA Instalado"
    )
    lote_bladder_snapshot = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Lote do Bladder (Snapshot)"
    )
    bladders_esperados_snapshot = models.CharField(
        max_length=200,
        verbose_name="BLAs Autorizados / Esperados (Snapshot)"
    )
    started_at = models.DateTimeField(
        db_index=True,
        verbose_name="Data/Hora de Início da Divergência"
    )
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Data/Hora de Resolução"
    )
    duracao_segundos = models.PositiveIntegerField(
        default=0,
        verbose_name="Duração da Divergência (s)"
    )
    passadas_produzidas_em_divergencia = models.PositiveIntegerField(
        default=0,
        verbose_name="Passadas Produzidas em Divergência"
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="EM_ABERTO",
        db_index=True,
        verbose_name="Status do Evento"
    )
    resolvido_por = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        default="SETUP_CORRIGIDO",
        verbose_name="Forma de Resolução"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Criado em")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Atualizado em")

    class Meta:
        verbose_name = "Evento de Divergência de Setup de Bladder"
        verbose_name_plural = "Eventos de Divergência de Setup de Bladders"
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["cavity_config", "status"]),
            models.Index(fields=["codigo_bla_instalado", "status"]),
            models.Index(fields=["started_at"]),
            models.Index(fields=["ended_at"]),
        ]

    def __str__(self):
        return f"Divergência {self.cavity_config}: {self.codigo_bla_instalado} (Esperado: {self.bladders_esperados_snapshot}) [{self.status}]"



class ProductionPCPSetting(models.Model):
    chave = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Chave de Configuração"
    )
    valor = models.CharField(
        max_length=100,
        verbose_name="Valor"
    )
    descricao = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        verbose_name="Descrição"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuração Global PCP"
        verbose_name_plural = "Configurações Globais PCP"

    def __str__(self):
        return f"{self.chave} = {self.valor}"


class ProductionMatrixCatalog(models.Model):
    codigo_scada = models.PositiveSmallIntegerField(
        unique=True,
        blank=True,
        null=True,
        verbose_name="Código SCADA",
        help_text="Código inteiro único enviado pelo SCADA."
    )
    nome_scada = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        verbose_name="Nome no SCADA"
    )
    nome_exibicao = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        verbose_name="Nome para Exibição"
    )
    codigo = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="Código da Matriz",
        help_text="Código canônico da matriz (ex: 3, 37, 44)."
    )
    descricao = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        verbose_name="Descrição da Matriz",
        help_text="Descrição detalhada ou especificações."
    )
    produto = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Produto Padronizado",
        help_text="Nome/Código padronizado do pneu/produto."
    )
    medida_size = models.ForeignKey(
        ProductionMatrixSize,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="matrices",
        verbose_name="Medida (Tamanho)"
    )
    medida_str = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Medida Texto Bruto"
    )
    tempo_producao_segundos = models.PositiveIntegerField(
        default=760,
        verbose_name="Tempo de Produção (s)",
        help_text="Tempo total por pneu sem incluir o intervalo operacional entre pneus."
    )
    tempo_vulcanizacao_segundos = models.PositiveIntegerField(
        default=600,
        verbose_name="Tempo de Vulcanização (s)",
        help_text="Tempo da etapa física de cura no molde."
    )
    variante_sc = models.BooleanField(
        default=False,
        verbose_name="Variante Sem Câmara (S/C)"
    )
    aliases_scada = models.TextField(
        blank=True,
        null=True,
        verbose_name="Aliases no Scada",
        help_text="Variações de texto recebidas do Scada separadas por vírgula."
    )
    ativo = models.BooleanField(
        default=True,
        verbose_name="Ativo"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Catálogo de Matriz/Produto"
        verbose_name_plural = "Catálogo de Matrizes e Produtos"
        ordering = ["codigo_scada", "codigo"]

    def __str__(self):
        code_str = f"[{self.codigo_scada}]" if self.codigo_scada else f"[{self.codigo}]"
        display_name = self.nome_exibicao or self.nome_scada or self.produto or self.descricao or 'Sem descrição'
        return f"{code_str} {display_name}"


class ProductionTarget(models.Model):
    STATUS_CHOICES = [
        ("PLANEJADA", "Planejada"),
        ("AGUARDANDO_INSTALACAO", "Aguardando Instalação"),
        ("EM_PRODUCAO", "Em Produção"),
        ("ATINGIDA", "Atingida"),
        ("CONCLUIDA_PARCIAL", "Concluída Parcial"),
        ("CANCELADA", "Cancelada"),
        ("ATIVO", "Ativo - Legado"),
        ("CONCLUIDO", "Concluído - Legado"),
    ]

    date = models.DateField(
        verbose_name="Data da Meta"
    )
    shift = models.ForeignKey(
        ProductionShift,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="targets",
        verbose_name="Turno"
    )
    matrix_catalog = models.ForeignKey(
        ProductionMatrixCatalog,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="targets",
        verbose_name="Matriz (Catálogo)"
    )
    matriz_codigo = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Código da Matriz",
        help_text="Código da matriz para vínculo da meta."
    )
    produto = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Produto"
    )
    planned_quantity = models.PositiveIntegerField(
        verbose_name="Quantidade Planejada (Meta)"
    )
    priority = models.PositiveSmallIntegerField(
        default=1,
        verbose_name="Prioridade",
        help_text="Ordem de prioridade no plano do turno (1 = Maior prioridade)."
    )
    predicted_machine = models.ForeignKey(
        Machine,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="predicted_targets",
        verbose_name="Máquina Prevista"
    )
    predicted_cavity = models.ForeignKey(
        ProductionCavityConfig,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="predicted_targets",
        verbose_name="Cavidade Prevista"
    )
    observation = models.TextField(
        blank=True,
        null=True,
        verbose_name="Observação / Justificativa"
    )
    change_reason = models.TextField(
        blank=True,
        null=True,
        verbose_name="Motivo da Última Alteração",
        help_text="Justificativa registrada ao alterar meta com turno em andamento."
    )
    status = models.CharField(
        max_length=30,
        choices=STATUS_CHOICES,
        default="PLANEJADA",
        verbose_name="Status da Meta"
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_production_targets",
        verbose_name="Cadastrado por"
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="updated_production_targets",
        verbose_name="Atualizado por"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Meta de Produção Planejada"
        verbose_name_plural = "Metas de Produção Planejadas"
        ordering = ["-date", "shift__ordem_exibicao", "priority", "matriz_codigo"]

    def __str__(self):
        matrix_name = self.matrix_catalog.nome_exibicao if self.matrix_catalog else (self.matriz_codigo or 'Geral')
        return f"Meta {self.date} [{self.shift.nome if self.shift else 'Geral'}]: {matrix_name} = {self.planned_quantity} pneu(s)"


class ProductionPCPPlan(models.Model):
    SHIFT_CHOICES = [
        ("A", "Turno A"),
        ("B", "Turno B"),
        ("AMBOS", "Ambos os Turnos (A + B)"),
    ]
    STATUS_CHOICES = [
        ("PLANEJADO", "Planejado"),
        ("EM_PRODUCAO", "Em Produção"),
        ("ATINGIDA", "Atingida / Concluído"),
        ("CANCELADO", "Cancelado"),
    ]

    matriz = models.ForeignKey(
        ProductionMatrixCatalog,
        on_delete=models.PROTECT,
        related_name="pcp_plans",
        verbose_name="Matriz / Modelo"
    )
    data_hora_inicio = models.DateTimeField(
        verbose_name="Data/Hora de Início"
    )
    quantidade_programada = models.PositiveIntegerField(
        verbose_name="Quantidade Programada (Meta Total)"
    )
    turno_opcao = models.CharField(
        max_length=10,
        choices=SHIFT_CHOICES,
        default="AMBOS",
        verbose_name="Turno(s) Autorizado(s)"
    )
    cavidades_disponiveis = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        verbose_name="Cavidades Disponíveis (Capacidade Paralela)"
    )
    bladder = models.ForeignKey(
        ProductionBladder,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="pcp_plans",
        verbose_name="Bladder Compatível Selecionado"
    )

    # Snapshots dos parâmetros operacionais
    tempo_producao_utilizado = models.PositiveIntegerField(
        verbose_name="Tempo de Produção Utilizado (s)"
    )
    intervalo_utilizado = models.PositiveIntegerField(
        default=90,
        verbose_name="Intervalo Operacional Utilizado (s)"
    )
    perda_lixo_pct_utilizada = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0.50,
        verbose_name="Percentual Lixo Utilizado (%)"
    )
    perda_ia_pct_utilizada = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=1.00,
        verbose_name="Percentual IA Utilizado (%)"
    )

    # Resultados calculados
    lixo_estimado = models.PositiveIntegerField(
        default=0,
        verbose_name="Lixo Estimado (Pneus)"
    )
    ia_estimada = models.PositiveIntegerField(
        default=0,
        verbose_name="IA Estimada (Pneus)"
    )
    perda_total_estimada = models.PositiveIntegerField(
        default=0,
        verbose_name="Perda Total Estimada (Pneus)"
    )
    producao_boa_estimada = models.PositiveIntegerField(
        default=0,
        verbose_name="Produção Boa Estimada (Pneus)"
    )
    data_hora_fim_prevista = models.DateTimeField(
        verbose_name="Data/Hora Final Prevista"
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PLANEJADO",
        verbose_name="Status da Programação"
    )
    observacao = models.TextField(
        blank=True,
        null=True,
        verbose_name="Observações"
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_pcp_plans",
        verbose_name="Cadastrado por"
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="updated_pcp_plans",
        verbose_name="Atualizado por"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Programação PCP"
        verbose_name_plural = "Programações PCP"
        ordering = ["-created_at"]

    def __str__(self):
        return f"PCP #{self.pk} - {self.matriz.nome_exibicao}: {self.quantidade_programada} pneu(s) [{self.get_status_display()}]"


class ProductionPCPPlanShiftTarget(models.Model):
    pcp_plan = models.ForeignKey(
        ProductionPCPPlan,
        on_delete=models.CASCADE,
        related_name="shift_targets",
        verbose_name="Plano PCP"
    )
    date = models.DateField(
        verbose_name="Data do Turno"
    )
    shift = models.ForeignKey(
        ProductionShift,
        on_delete=models.CASCADE,
        related_name="pcp_shift_targets",
        verbose_name="Turno"
    )
    data_hora_inicio_janela = models.DateTimeField(
        verbose_name="Início da Janela"
    )
    data_hora_fim_janela = models.DateTimeField(
        verbose_name="Fim da Janela"
    )
    meta_prevista = models.PositiveIntegerField(
        verbose_name="Meta Prevista para este Turno"
    )
    target_legado = models.ForeignKey(
        ProductionTarget,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="pcp_shift_breakdowns",
        verbose_name="Registro de Meta Legado"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Meta de Turno PCP"
        verbose_name_plural = "Metas de Turnos PCP"
        ordering = ["date", "shift__ordem_exibicao"]

    def __str__(self):
        return f"{self.date} [{self.shift.nome}]: {self.meta_prevista} pneu(s)"


class ProductionPCPPlanHistory(models.Model):
    ACTION_CHOICES = [
        ("CRIACAO", "Criação"),
        ("EDICAO", "Edição"),
        ("CANCELAMENTO", "Cancelamento"),
        ("EXCLUSAO", "Exclusão"),
    ]

    pcp_plan = models.ForeignKey(
        ProductionPCPPlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="history_entries",
        verbose_name="Plano PCP"
    )
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="pcp_plan_history_entries",
        verbose_name="Usuário"
    )
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Data/Hora da Ação")
    action_type = models.CharField(max_length=30, choices=ACTION_CHOICES, verbose_name="Tipo de Ação")

    quantity_before = models.IntegerField(null=True, blank=True, verbose_name="Qtd Anterior")
    quantity_after = models.IntegerField(null=True, blank=True, verbose_name="Qtd Nova")

    shift_choice_before = models.CharField(max_length=20, null=True, blank=True, verbose_name="Turno Anterior")
    shift_choice_after = models.CharField(max_length=20, null=True, blank=True, verbose_name="Turno Novo")

    cavities_before = models.IntegerField(null=True, blank=True, verbose_name="Cavidades Anterior")
    cavities_after = models.IntegerField(null=True, blank=True, verbose_name="Cavidades Novas")

    final_dt_before = models.DateTimeField(null=True, blank=True, verbose_name="Término Anterior")
    final_dt_after = models.DateTimeField(null=True, blank=True, verbose_name="Término Novo")

    reason = models.TextField(null=True, blank=True, verbose_name="Motivo / Observações")

    class Meta:
        db_table = "production_pcp_plan_history"
        verbose_name = "Histórico de Programação PCP"
        verbose_name_plural = "Históricos de Programação PCP"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Histórico PCP #{self.pcp_plan_id} [{self.get_action_type_display()}] em {self.created_at.strftime('%d/%m/%Y %H:%M')}"


class ProductionCavityMatrixInstallation(models.Model):
    """Matriz local vigente; os eventos guardam cada instalação sem afetar o SCADA."""

    SOURCE_CHOICES = [("MANUAL", "Correção manual"), ("MATRIZARIA", "Matrizaria")]
    cavity_config = models.OneToOneField(
        ProductionCavityConfig, on_delete=models.CASCADE, related_name="local_matrix_installation"
    )
    matrix_catalog = models.ForeignKey(ProductionMatrixCatalog, on_delete=models.PROTECT)
    matrix_physical = models.ForeignKey(
        "matrizaria.MatrizFisica", null=True, blank=True, on_delete=models.PROTECT,
        related_name="current_production_installations",
    )
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default="MANUAL")
    source_reference = models.CharField(max_length=100, blank=True)
    reason = models.TextField()
    updated_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Matriz local instalada na cavidade"
        verbose_name_plural = "Matrizes locais instaladas nas cavidades"


class ProductionCavityMatrixInstallationEvent(models.Model):
    cavity_config = models.ForeignKey(
        ProductionCavityConfig, on_delete=models.PROTECT, related_name="local_matrix_events"
    )
    previous_matrix_catalog = models.ForeignKey(
        ProductionMatrixCatalog, null=True, blank=True, on_delete=models.PROTECT,
        related_name="installation_events_as_previous"
    )
    matrix_catalog = models.ForeignKey(
        ProductionMatrixCatalog, on_delete=models.PROTECT, related_name="installation_events"
    )
    previous_matrix_physical = models.ForeignKey(
        "matrizaria.MatrizFisica", null=True, blank=True, on_delete=models.PROTECT,
        related_name="production_installation_events_as_previous",
    )
    matrix_physical = models.ForeignKey(
        "matrizaria.MatrizFisica", null=True, blank=True, on_delete=models.PROTECT,
        related_name="production_installation_events",
    )
    solicitacao_matrizaria = models.OneToOneField(
        "matrizaria.SolicitacaoServicoMatrizaria", null=True, blank=True,
        on_delete=models.PROTECT, related_name="production_installation_event",
    )
    source = models.CharField(max_length=20, choices=ProductionCavityMatrixInstallation.SOURCE_CHOICES)
    source_reference = models.CharField(max_length=100, blank=True)
    reason = models.TextField()
    changed_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    changed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-changed_at", "-id"]
        verbose_name = "Evento de instalação local de matriz"
        verbose_name_plural = "Eventos de instalação local de matriz"


class ProductionCavityShiftTarget(models.Model):
    """Meta manual do turno de uma cavidade; prevalece apenas no card atual."""

    cavity_config = models.ForeignKey(
        ProductionCavityConfig, on_delete=models.CASCADE, related_name="manual_shift_targets"
    )
    date = models.DateField()
    shift = models.ForeignKey(ProductionShift, on_delete=models.PROTECT)
    planned_quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    reason = models.TextField()
    updated_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["cavity_config", "date", "shift"], name="uniq_cavity_shift_target")
        ]
        verbose_name = "Meta manual por cavidade e turno"
        verbose_name_plural = "Metas manuais por cavidade e turno"


class ProductionCavityShiftTargetEvent(models.Model):
    target = models.ForeignKey(
        ProductionCavityShiftTarget, on_delete=models.PROTECT, related_name="events"
    )
    previous_quantity = models.PositiveIntegerField(null=True, blank=True)
    planned_quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    reason = models.TextField()
    changed_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    changed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-changed_at", "-id"]
        verbose_name = "Alteração de meta manual do turno"
        verbose_name_plural = "Alterações de metas manuais do turno"


class PressCycleStage(models.Model):
    PRESS_CHOICES = [(number, f"Prensa {number:02d}") for number in range(1, 13)]

    press_number = models.PositiveSmallIntegerField("Prensa", choices=PRESS_CHOICES)
    name = models.CharField("Etapa", max_length=80)
    xid = models.CharField("XID", max_length=50, unique=True)
    position = models.PositiveSmallIntegerField("Ordem", default=10)
    parallel_group = models.CharField("Grupo paralelo", max_length=40, blank=True)
    active = models.BooleanField("Ativa", default=True)
    initial_stage = models.CharField(max_length=80, blank=True, editable=False)

    class Meta:
        ordering = ["press_number", "position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["press_number", "name"], name="uniq_press_cycle_stage_name"),
        ]
        verbose_name = "Etapa do ciclo da prensa"
        verbose_name_plural = "Etapas do ciclo das prensas"





