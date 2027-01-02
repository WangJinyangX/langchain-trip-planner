package com.tripplanner.domain;

import com.tripplanner.agent.AgentClient;
import com.tripplanner.api.ApiException;
import com.tripplanner.persistence.*;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.Timestamp;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import org.springframework.beans.factory.annotation.Value;
import org.slf4j.MDC;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.event.ContextClosedEvent;
import org.springframework.context.event.EventListener;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

@Service
@org.springframework.context.annotation.DependsOn("singleInstance")
public class TaskService {
  private static final Logger log = LoggerFactory.getLogger(TaskService.class);
  private final TaskMapper tasks;
  private final HistoryMapper history;
  private final TransactionTemplate tx;
  private final AgentClient agent;
  private final JsonMapper json;
  private final TripLedgerService ledger;
  private final BusinessMetrics metrics;
  private final ExecutorService pool;
  private final Semaphore slots;
  private final ConcurrentHashMap<String, FutureTask<Void>> active = new ConcurrentHashMap<>();
  private final int timeout, queueLimit, userLimit, userDaily, globalDaily;
  private volatile boolean closing;
  @org.springframework.beans.factory.annotation.Autowired private PlanningInputService planning;
  @org.springframework.beans.factory.annotation.Autowired private ExecutionGovernanceService governance;
  @org.springframework.beans.factory.annotation.Autowired private SingleInstance singleInstance;
  @org.springframework.beans.factory.annotation.Autowired private com.tripplanner.security.AccountAccess accountAccess;
  @org.springframework.beans.factory.annotation.Autowired private UserQuotaService userQuotas;

  @Value("${WORKERS_ENABLED:true}")
  private boolean workersEnabled;

  public TaskService(
      TaskMapper tasks,
      HistoryMapper history,
      TransactionTemplate tx,
      AgentClient agent,
      JsonMapper json,
      TripLedgerService ledger,
      BusinessMetrics metrics,
      @Value("${LLM_REQUEST_MAX_CONCURRENCY:4}") int concurrency,
      @Value("${TRIP_TASK_TIMEOUT_SECONDS:300}") int timeout,
      @Value("${TRIP_TASK_QUEUE_LIMIT:32}") int queueLimit,
      @Value("${TRIP_USER_ACTIVE_LIMIT:4}") int userLimit,
      @Value("${TRIP_USER_DAILY_LIMIT:50}") int userDaily,
      @Value("${TRIP_GLOBAL_DAILY_LIMIT:500}") int globalDaily) {
    this.tasks = tasks;
    this.history = history;
    this.tx = tx;
    this.agent = agent;
    this.json = json;
    this.ledger = ledger;
    this.metrics = metrics;
    this.timeout = timeout;
    this.queueLimit = queueLimit;
    this.userLimit = userLimit;
    this.userDaily = userDaily;
    this.globalDaily = globalDaily;
    slots = new Semaphore(concurrency);
    pool = Executors.newFixedThreadPool(concurrency);
  }

  @PostConstruct
  void recover() {
    if (workersEnabled) tasks.recover();
  }

  @EventListener(ContextClosedEvent.class)
  void beginShutdown() {
    // The Agent can report a failed callback as soon as Jetty stops accepting requests.
    closing = true;
  }

  @PreDestroy
  synchronized void close() {
    closing = true;
    try {
      // Persist the shutdown reason before interrupting HTTP workers. Otherwise
      // their catch block can win the race and misclassify restart as a timeout.
      if (workersEnabled) tasks.recover();
    } finally {
      active.values().forEach(f -> f.cancel(true));
      pool.shutdownNow();
    }
  }

  public synchronized ObjectNode submit(
      long uid, ObjectNode input, String key, String requestId, ObjectNode revision) {
    return submit(uid,input,key,requestId,revision,null);
  }

  private ObjectNode submit(
      long uid, ObjectNode input, String key, String requestId, ObjectNode revision,String resumeParent) {
    if (closing) throw new ApiException(503, "服务正在停止，请稍后重试", "PROCESS_INTERRUPTED");
    accountAccess.requireVerified(uid);
    if(workersEnabled&&!singleInstance.owned())throw new ApiException(503,"调度器正在恢复，请稍后重试","SCHEDULER_OWNERSHIP_LOST");
    ObjectNode body = TripRequests.normalize(input);
    if (revision != null) {
      revision=revision.deepCopy();
      var parent=planning.row(uid,revision.path("record_id").asLong(),false);
      if(((Number)parent.get("version")).intValue()!=revision.path("version").asInt())throw new ApiException(409,"行程已变化","VERSION_CONFLICT");
      int current=((Number)parent.get("planning_revision")).intValue();
      if(revision.has("planning_revision")&&revision.path("planning_revision").asInt()!=current)throw new ApiException(409,"规划输入已变化","PLANNING_INPUT_CONFLICT");
      revision.put("planning_revision",current);
      body.set("planning_input",planning.input(parent));
      var scope=revision.path("revision_scope");
      if(!scope.isObject()){var fallback=revision.putObject("revision_scope");fallback.putArray("day_indices").add(revision.path("day_index").asInt());scope=fallback;}
      var originalActivities=PlanningInputService.activities(PlanningInputService.stableIds((ObjectNode)json.readTree(parent.get("plan_json").toString())));
      for(var activity:scope.path("activity_ids"))if(!originalActivities.containsKey(activity.asText()))throw new ApiException(422,"修改范围活动不存在");
      ((ObjectNode)body.path("planning_input")).set("revision_scope",scope.deepCopy());
      body.set("planning_input",PlanningInputService.normalize(body.path("planning_input"),body.path("travel_days").asInt()));
      body.set("_revision", revision);
    }
    String idempotency = key == null ? UUID.randomUUID().toString() : key;
    if (idempotency.isEmpty() || idempotency.length() > 128)
      throw new ApiException(422, "Idempotency-Key 长度必须为 1–128");
    String payload = json.writeValueAsString(canonical(body));
    String fingerprint;
    try {
      fingerprint =
          HexFormat.of()
              .formatHex(
                  MessageDigest.getInstance("SHA-256")
                      .digest(payload.getBytes(StandardCharsets.UTF_8)));
    } catch (Exception ex) {
      throw new IllegalStateException(ex);
    }
    var existing = tasks.byKey(uid, idempotency);
    if (existing != null) {
      if(resumeParent!=null&&!resumeParent.equals(existing.get("resumed_from")))
        throw new ApiException(409,"该幂等键已用于其他任务，请使用新的恢复幂等键","RESUME_KEY_CONFLICT");
      if (!fingerprint.equals(existing.get("fingerprint"))
          && !canonical(json.readTree(existing.get("request_json").toString()))
              .equals(canonical(body))) throw new ApiException(409, "同一幂等键不能用于不同请求");
      return response(uid, existing.get("id").toString(), true);
    }
    if (!agent.available())
      throw new ApiException(503, "智能规划暂不可用，传统行程功能仍可使用", "AGENT_UNAVAILABLE");
    if (tasks.activeUser(uid) >= userQuotas.limit(uid,"active_tasks"))
      throw new ApiException(429, "您的待处理任务过多", "USER_QUEUE_FULL");
    if (tasks.daily() >= globalDaily || tasks.dailyUser(uid) >= userQuotas.limit(uid,"daily_tasks"))
      throw new ApiException(429, "今日规划任务额度已用完（UTC日界）", "DAILY_TASK_LIMIT");
    if (tasks.active() >= queueLimit) throw new ApiException(429, "规划队列已满", "TASK_QUEUE_FULL");
    String id = UUID.randomUUID().toString();
    var taskData=Map.<String,Object>of(
            "id",
            id,
            "user_id",
            uid,
            "idempotency_key",
            idempotency,
            "fingerprint",
            fingerprint,
            "request_json",
            payload,
            "request_id",
            requestId == null ? "" : requestId.substring(0, Math.min(64, requestId.length())),
            "deadline_at",
            Timestamp.valueOf(LocalDateTime.now(ZoneOffset.UTC).plusSeconds(timeout)));
    tx.executeWithoutResult(s->{
      userQuotas.lockActive(uid);
      tasks.insert(taskData);
      if(resumeParent!=null)governance.linkResume(id,resumeParent);
    });
    return response(uid, id, false);
  }

  private JsonNode canonical(JsonNode value) {
    if (value.isObject()) {
      var result = json.createObjectNode();
      var names = new TreeSet<String>();
      value.propertyNames().forEach(names::add);
      names.forEach(n -> result.set(n, canonical(value.get(n))));
      return result;
    }
    if (value.isArray()) {
      var result = json.createArrayNode();
      value.forEach(v -> result.add(canonical(v)));
      return result;
    }
    return value;
  }

  private ObjectNode response(long uid, String id, boolean cached) {
    var r = json.createObjectNode().put("success", true).put("cached", cached);
    r.set("data", snapshot(uid, id));
    return r;
  }

  public Map<String, Object> owned(long uid, String id) {
    var t = tasks.owned(uid, id);
    if (t == null) throw new ApiException(404, "任务不存在");
    return t;
  }

  public ObjectNode snapshot(long uid, String id) {
    var row = owned(uid, id);
    var state = json.createObjectNode();
    for (String field : List.of("id", "status", "stage", "percent", "message", "error_code", "resumed_from", "execution_id"))
      state.set(field, json.valueToTree(row.get(field)));
    state.set("usage", json.readTree(row.get("usage_json").toString()));
    state.set("recovery", json.readTree(row.get("recovery_json").toString()));
    state.put(
        "deadline_at",
        ((Timestamp) row.get("deadline_at"))
            .toLocalDateTime()
            .toInstant(ZoneOffset.UTC)
            .toString());
    state.put(
        "retryable",
        !Set.of("", "VERSION_CONFLICT", "RESULT_DELETED", "UPSTREAM_CONFIG_ERROR")
            .contains(row.get("error_code").toString()));
    if (Set.of("succeeded", "needs_attention").contains(row.get("status"))) {
      var record =
          row.get("record_id") == null
              ? null
              : history.owned(uid, ((Number) row.get("record_id")).longValue());
      if (record == null)
        state.put("status", "failed").put("error_code", "RESULT_DELETED").put("message", "行程已删除");
      else {
        record=planning.view(record);
        var result =
            state
                .putObject("result")
                .put("success", true)
                .put("saved", true)
                .put("message", row.get("message").toString())
                .put("task_id", id);
        result.set("id", json.valueToTree(record.get("id")));
        result.set("version", json.valueToTree(record.get("version")));
        result.set("data", json.readTree(record.get("plan_json").toString()));
        result.set("quality", json.readTree(record.get("quality_json").toString()));
      }
    }
    return state;
  }

  public ObjectNode cancel(long uid, String id) {
    var task = owned(uid, id);
    tasks.cancel(uid, id);
    var running = active.get(id);
    if (running != null) running.cancel(true);
    if (task.get("execution_id") != null)
      try {
        agent.post("/executions/" + task.get("execution_id") + "/cancel", Map.of());
      } catch (Exception ignored) {
      }
    var response = json.createObjectNode().put("success", true);
    response.set("data", snapshot(uid, id));
    return response;
  }

  public ObjectNode retry(long uid, String id, String key, String requestId) {
    var row = owned(uid, id);
    if (!Set.of("failed", "cancelled", "needs_attention").contains(row.get("status")))
      throw new ApiException(409, "只有失败、取消或草稿任务可以重试");
    requireRecoverableResult(uid, row);
    var body = (ObjectNode) json.readTree(row.get("request_json").toString());
    var revision = (ObjectNode) body.remove("_revision");
    return submit(uid, body, key, requestId, revision);
  }

  public synchronized ObjectNode resume(long uid,String id,String key,String requestId) {
    var row=owned(uid,id);
    if(!Set.of("failed","cancelled","needs_attention").contains(row.get("status")))throw new ApiException(409,"只有中断或未完成任务可恢复");
    requireRecoverableResult(uid, row);
    var body=(ObjectNode)json.readTree(row.get("request_json").toString());
    var revision=(ObjectNode)body.remove("_revision");
    return submit(uid,body,key,requestId,revision,id);
  }

  private void requireRecoverableResult(long uid, Map<String, Object> task) {
    if(json.readTree(task.get("request_json").toString()).path("_payload_expired").asBoolean(false))
      throw new ApiException(409,"任务恢复资料已超过保留期，请从当前行程新建任务","TASK_PAYLOAD_EXPIRED");
    if (!"needs_attention".equals(task.get("status"))) return;
    var record = task.get("record_id") == null ? null
        : history.owned(uid, ((Number) task.get("record_id")).longValue());
    if (record == null)
      throw new ApiException(409, "任务关联的行程已删除，不能恢复或重新提交", "RESULT_DELETED");
    var quality = json.readTree(record.get("quality_json").toString());
    // A completed assistant execution is a proposal awaiting its own review
    // lifecycle, not an interrupted generation. Inspect the saved result rather
    // than the request, so failed/cancelled assistant generations can recover.
    if (quality.path("assistant_confirmation_required").asBoolean(false)
        || !quality.path("assistant_proposal_status").asText("").isBlank())
      throw new ApiException(409,
          "已生成的助手提案不能通过任务恢复或重新提交，请打开方案查看状态并确认或放弃；需要新调整请从原行程发起",
          "ASSISTANT_PROPOSAL_REVIEW_REQUIRED");
  }

  @Scheduled(fixedDelay = 250)
  public synchronized void tick() {
    if (!workersEnabled || closing || !singleInstance.owned()) return;
    tasks.expire();
    active.forEach(
        (id, future) -> {
          var row = tasks.get(id);
          if (row == null || !"running".equals(row.get("status"))) future.cancel(true);
        });
    if (!slots.tryAcquire()) return;
    String execution = UUID.randomUUID().toString();
    Map<String, Object> row;
    try {
      row = tx.execute(s -> tasks.claim(execution));
    } catch (Exception ex) {
      slots.release();
      throw ex;
    }
    if (row == null) {
      slots.release();
      return;
    }
    String id = row.get("id").toString();
    var future =
        new FutureTask<Void>(
            () -> {
              execute(row);
              return null;
            });
    active.put(id, future);
    try {
      pool.execute(
          () -> {
            try {
              future.run();
            } finally {
              active.remove(id);
              slots.release();
            }
          });
    } catch (Exception ex) {
      active.remove(id);
      slots.release();
      tasks.fail(id, execution, "WORKER_START_FAILED", "执行线程启动失败");
    }
  }

  private void execute(Map<String, Object> task) {
    try (var ignored =
        MDC.putCloseable(
            "request_id", BusinessAuditService.safeRequestId(task.get("request_id").toString()))) {
      executeCorrelated(task);
    }
  }

  private void executeCorrelated(Map<String, Object> task) {
    String id = task.get("id").toString(), execution = task.get("execution_id").toString();
    long uid = ((Number) task.get("user_id")).longValue();
    var body = (ObjectNode) json.readTree(task.get("request_json").toString());
    var revision = (ObjectNode) body.remove("_revision");
    Instant deadline =
        ((Timestamp) task.get("deadline_at")).toLocalDateTime().toInstant(ZoneOffset.UTC);
    long executionStarted = System.nanoTime();
    log.info("task_execution_started task_id={} execution_id={}", id, execution);
    try {
      var request =
          json.createObjectNode()
              .put("protocol_version", body.has("planning_input") ? 2 : 1)
              .put("task_id", id)
              .put("execution_id", execution)
              .put("user_id", uid)
              .put("request_id", task.get("request_id").toString())
              .put("deadline_at", deadline.toString());
      request.set("request", body);
      if(body.has("_resume_from")) { request.set("resume_from",body.remove("_resume_from")); }
      if (revision != null && revision.path("record_id").asLong(0) > 0) {
        var parent = history.owned(uid, revision.path("record_id").asLong(0));
        if (parent == null
            || ((Number) parent.get("version")).intValue() != revision.path("version").asInt(0))
          throw new ApiException(409, "行程已变更", "VERSION_CONFLICT");
        planning.checkRevision(uid,revision.path("record_id").asLong(),revision.path("planning_revision").asInt());
        request.set("original_plan", PlanningInputService.stableIds((ObjectNode)json.readTree(parent.get("plan_json").toString())));
        request.set("original_version", revision.path("version"));
        request.set("day_index", revision.path("day_index"));
        request.set("instruction", revision.path("instruction"));
      }
      agent.generate(
          request,
          Duration.between(Instant.now(), deadline),
          (event, data) -> {
            if ((workersEnabled&&!singleInstance.owned()) || !"running".equals(tasks.get(id).get("status")) || Instant.now().isAfter(deadline))
              throw new ApiException(409, "任务已终结", "TASK_TIMEOUT");
            if (event.equals("error"))
              throw ApiException.planningFailure(data.path("code").asText("GENERATION_FAILED"));
            if (event.equals("progress")) {
              task.put("stage", data.path("stage").asText(""));
              task.put("percent", data.path("percent").asInt(0));
              task.put("message", data.path("message").asText(""));
              tasks.progress(task);
            }
            if (event.equals("usage")) {
              task.put("usage_json", json.writeValueAsString(data));
              tasks.progress(task);
            }
            if (event.equals("result")) {
              long validationStarted = System.nanoTime();
              if (data.path("protocol_version").asInt(0) != request.path("protocol_version").asInt())
                throw new ApiException(503, "结果协议版本不匹配", "AGENT_PROTOCOL_ERROR");
              if (!execution.equals(data.path("execution_id").asText("")))
                throw new ApiException(503, "执行结果编号不匹配", "AGENT_PROTOCOL_ERROR");
              if (!(data.path("plan") instanceof ObjectNode plan))
                throw new ApiException(503, "行程结果结构无效", "AGENT_PROTOCOL_ERROR");
              if (!(data.path("quality") instanceof ObjectNode quality))
                throw new ApiException(503, "质量结果结构无效", "AGENT_PROTOCOL_ERROR");
              validateAgentDecision(plan, quality, body);
              TrustedCandidates.verify(
                  plan, data.path("trusted_candidates"), request.get("original_plan"));
              quality.set("usage", data.path("usage"));
              ObjectNode timings =
                  quality.path("timings") instanceof ObjectNode existing
                      ? existing
                      : quality.putObject("timings");
              timings.put(
                  "java_protocol_validation_ms",
                  TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - validationStarted));
              log.info(
                  "agent_plan_accepted task_id={} outcome={} protocol_validation_ms={}",
                  id,
                  quality.path("outcome").asText(""),
                  timings.path("java_protocol_validation_ms").asLong(0));
              complete(task, body, plan, quality, revision);
            }
          });
      metrics.recordTaskExecution("success", System.nanoTime() - executionStarted);
      log.info(
          "task_execution_finished task_id={} execution_id={} elapsed_ms={}",
          id,
          execution,
          TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - executionStarted));
    } catch (Exception ex) {
      String code =
          closing
              ? "PROCESS_INTERRUPTED"
              : ex instanceof ApiException ae
                  ? (ae.code.isBlank()?"INVALID_AGENT_RESULT":ae.code)
                  : ex instanceof InterruptedException || !Instant.now().isBefore(deadline)
                      ? "TASK_TIMEOUT"
                      : "AGENT_CONNECTION_LOST";
      // A process that lost scheduler ownership cannot update even terminal
      // task metadata. The controlled restart recovers its interrupted tasks.
      if (!workersEnabled || singleInstance.owned())
        tasks.fail(id, execution, code, ApiException.taskFailureMessage(code));
      metrics.recordTaskExecution("failed", System.nanoTime() - executionStarted);
      log.warn(
          "task_execution_failed task_id={} execution_id={} code={} type={} elapsed_ms={}",
          id,
          execution,
          code,
          ex.getClass().getSimpleName(),
          TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - executionStarted));
      if (ex instanceof InterruptedException) Thread.currentThread().interrupt();
    }
  }

  private void validateAgentDecision(ObjectNode plan, ObjectNode quality, ObjectNode request) {
    String outcome = quality.path("outcome").asText("");
    if (!Set.of("complete", "degraded", "draft").contains(outcome)
        || !quality.path("issues").isArray())
      throw new ApiException(503, "Agent 质量决策无效", "AGENT_PROTOCOL_ERROR");
    if (!plan.path("city").equals(request.path("city"))
        || !plan.path("start_date").equals(request.path("start_date"))
        || !plan.path("end_date").equals(request.path("end_date"))
        || !plan.path("days").isArray()
        || plan.path("days").size() != request.path("travel_days").asInt(0))
      throw new ApiException(503, "Agent 行程与原始请求不一致", "AGENT_PROTOCOL_ERROR");
    LocalDate start = LocalDate.parse(request.path("start_date").asText(""));
    for (int index = 0; index < plan.path("days").size(); index++) {
      JsonNode day = plan.path("days").get(index);
      if (day.path("day_index").asInt(-1) != index
          || !start.plusDays(index).toString().equals(day.path("date").asText(""))
          || !day.path("attractions").isArray())
        throw new ApiException(503, "Agent 每日行程结构无效", "AGENT_PROTOCOL_ERROR");
    }
  }

  private void complete(
      Map<String, Object> task,
      ObjectNode body,
      ObjectNode plan,
      ObjectNode quality,
      ObjectNode revision) {
    PlanningInputService.stableIds(plan);
    if(body.has("planning_input"))quality.set("planning_dependencies",planning.dependencies(plan,body.path("planning_input")));
    boolean assistantProposal =
        revision != null && !revision.path("assistant_conversation_id").asText("").isBlank();
    if (assistantProposal) {
      String validatedOutcome = quality.path("outcome").asText("");
      quality.put("validated_outcome", validatedOutcome);
      quality.put("outcome", "draft");
      quality.put("assistant_confirmation_required", true);
      quality.put("assistant_proposal_status", "pending");
      quality.put("assistant_conversation_id", revision.path("assistant_conversation_id").asText());
      quality.putObject("revision_parent")
          .put("record_id", revision.path("record_id").asLong(0))
          .put("version", revision.path("version").asInt(0))
          .put("planning_revision",revision.path("planning_revision").asInt(1));
      quality.set("revision_scope",revision.path("revision_scope"));
    }
    boolean draft = quality.path("outcome").asText("").equals("draft");
    if (!body.path("planning_input").hasNonNull("attraction_count") && plan.path("days").valueStream().anyMatch(d -> d.path("attractions").isEmpty() && (!body.has("planning_input")||d.path("timeline").valueStream().noneMatch(e->Set.of("attraction","meal","commitment").contains(e.path("kind").asText())))))
      throw new ApiException(503, "至少一天没有可验证景点，已拒绝保存", "TRUSTED_POI_UNAVAILABLE");
    task.put(
        "status",
        draft
            ? BusinessTypes.TaskStatus.NEEDS_ATTENTION.wire()
            : BusinessTypes.TaskStatus.SUCCEEDED.wire());
    task.put(
        "message",
        assistantProposal
            ? "Agent 改排方案待确认，原行程尚未更新"
            : draft ? "Agent 已保存未完成草稿，请查看缺口并调整" : "Agent 行程已生成并保存");
    if (draft && revision != null && !assistantProposal) quality.set("revision_parent", revision);
    tx.executeWithoutResult(
        status -> {
          if(workersEnabled&&!singleInstance.owned())throw new ApiException(503,"调度器所有权丢失，旧执行已拒绝写回","SCHEDULER_OWNERSHIP_LOST");
          userQuotas.lockActive(((Number)task.get("user_id")).longValue());
          if (tasks.finish(task) != 1) {
            status.setRollbackOnly();
            return;
          }
          long uid = ((Number) task.get("user_id")).longValue(), recordId;
          if(revision!=null){
            planning.checkRevision(uid,revision.path("record_id").asLong(),revision.path("planning_revision").asInt());
            planning.protect(uid,revision.path("record_id").asLong(),plan,revision.path("revision_scope"),true);
            var changedDays=new HashSet<Integer>();revision.path("revision_scope").path("day_indices").forEach(d->changedDays.add(d.asInt()));
            planning.bindPersisted(uid,revision.path("record_id").asLong(),plan,changedDays.isEmpty()?null:changedDays);
          }
          if (revision != null && !draft) {
            recordId = revision.path("record_id").asLong(0);
            if (history.update(
                    Map.of(
                        "id",
                        recordId,
                        "user_id",
                        uid,
                        "version",
                        revision.path("version").asInt(0),
                        "plan_json",
                        json.writeValueAsString(plan),
                        "quality_json",
                        json.writeValueAsString(quality)))
                != 1) throw new ApiException(409, "行程版本冲突", "VERSION_CONFLICT");
            ledger.capture(uid, recordId, "agent_revision", task.get("request_id").toString());
          } else {
            var record = new HashMap<String, Object>();
            for (String f :
                List.of(
                    "city",
                    "departure_city",
                    "start_date",
                    "end_date",
                    "transportation",
                    "accommodation",
                    "free_text_input")) record.put(f, body.path(f).asText(""));
            record.put("travel_days", body.path("travel_days").asInt(0));
            record.put("traveler_count", body.path("traveler_count").asInt(1));
            record.put("room_count", body.path("room_count").asInt(1));
            record.put("budget_total", body.path("budget_total").isNull() ? null : body.path("budget_total").asInt());
            record.put("preferences", json.writeValueAsString(body.path("preferences")));
            record.put("user_id", uid);
            record.put("plan_json", json.writeValueAsString(plan));
            record.put("quality_json", json.writeValueAsString(quality));
            record.put("title", body.path("city").asText("") + (assistantProposal ? "改排方案" : "旅行计划"));
            record.put(
                "source",
                revision != null
                    ? BusinessTypes.TripSource.ASSISTANT_REVISION.wire()
                    : BusinessTypes.TripSource.AGENT.wire());
            record.put("last_verified_at", java.sql.Timestamp.from(java.time.Instant.now()));
            history.insert(record);
            recordId = ((Number) record.get("id")).longValue();
            if(body.has("planning_input"))planning.saveInput(recordId,body.path("planning_input"));
            if(revision==null){
              planning.bindPersisted(uid,recordId,plan,null);
              planning.storeBoundPlan(recordId,plan);
            }
            ledger.capture(
                uid,
                recordId,
                assistantProposal ? "assistant_proposal" : revision != null ? "agent_revision" : "agent_create",
                task.get("request_id").toString());
          }
          if (!draft) history.outbox(recordId, uid, "upsert");
          tasks.attach(task.get("id").toString(), recordId);
          if (assistantProposal) metrics.recordAssistantProposalAfterCommit("created");
          else metrics.recordPlanOutcomeAfterCommit(quality.path("outcome").asText("draft"));
        });
  }
}
