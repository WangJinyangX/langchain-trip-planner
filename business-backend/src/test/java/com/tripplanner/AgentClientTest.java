package com.tripplanner;

import static org.junit.jupiter.api.Assertions.*;

import com.sun.net.httpserver.HttpServer;
import com.tripplanner.api.ApiException;
import com.tripplanner.agent.AgentClient;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.json.JsonMapper;

class AgentClientTest {
  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.CsvSource({
      "USER_OUTBOUND_QUOTA,429", "CAMPAIGN_SAMPLE_NOT_REGISTERED,409", "CAMPAIGN_WORKFLOW_EXHAUSTED,429",
      "MEAL_UNAVAILABLE,409", "MEAL_CONSTRAINT_UNMET,409"})
  void streamedPlanningRejectionDoesNotOpenTheSharedCircuit(String code, int status) throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    var calls = new AtomicInteger();
    server.createContext("/internal/v1/executions", exchange -> {
      String event = calls.incrementAndGet() <= 6
          ? "event: error\ndata: {\"code\":\"" + code + "\"}\n\n" : "event: result\ndata: {}\n\n";
      byte[] bytes = event.getBytes(StandardCharsets.UTF_8);
      exchange.sendResponseHeaders(200, bytes.length);
      exchange.getResponseBody().write(bytes);
      exchange.close();
    });
    server.start();
    try {
      var client = new AgentClient("http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      java.util.function.BiConsumer<String, tools.jackson.databind.JsonNode> handle = (event, data) -> {
        if (event.equals("error")) throw ApiException.planningFailure(data.path("code").asText());
        assertEquals("result", event);
      };
      for (int i = 0; i < 6; i++) {
        var error = assertThrows(ApiException.class, () -> client.generate(Map.of(), Duration.ofSeconds(3), handle));
        assertEquals(status, error.status);
        assertEquals(code, error.code);
      }
      client.generate(Map.of(), Duration.ofSeconds(3), handle);
      assertEquals(7, calls.get());
      if (code.startsWith("MEAL_")) {
        assertFalse(ApiException.isOutboundRejection(409, code));
        assertTrue(ApiException.taskFailureMessage(code).contains("调整要求"));
      }
      assertEquals(503, ApiException.planningFailure("GENERATION_FAILED").status);
    } finally {
      server.stop(0);
    }
  }

  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.CsvSource({
      "USER_OUTBOUND_QUOTA,429", "OUTBOUND_BUDGET_EXHAUSTED,429", "CAMPAIGN_BUDGET_EXHAUSTED,429",
      "CAMPAIGN_WORKFLOW_EXHAUSTED,429", "CAMPAIGN_ID_MISMATCH,409"})
  void reservationRejectionDoesNotBlockOtherUsers(String code, int status) throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    var calls = new AtomicInteger();
    server.createContext("/internal/v1/capabilities/poi-search", exchange -> {
      boolean rejected = calls.incrementAndGet() <= 6;
      byte[] body = (rejected ? new JsonMapper().writeValueAsString(Map.of("code", code)) : "{}")
          .getBytes(StandardCharsets.UTF_8);
      exchange.sendResponseHeaders(rejected ? status : 200, body.length);
      exchange.getResponseBody().write(body);
      exchange.close();
    });
    server.start();
    try {
      var client = new AgentClient("http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      for (int i = 0; i < 6; i++) {
        var error = assertThrows(ApiException.class, () -> client.get("/capabilities/poi-search", Map.of()));
        assertEquals(status, error.status);
        assertEquals(code, error.code);
      }
      assertNotNull(client.get("/capabilities/poi-search", Map.of()));
      assertEquals(7, calls.get());
    } finally {
      server.stop(0);
    }
  }

  @Test void readCapabilitiesUseAnAuthenticatedGetWithEncodedQueryParameters() throws Exception {
    var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
    var observed=new java.util.concurrent.atomic.AtomicReference<Map<String,String>>();
    server.createContext("/internal/v1/capabilities/poi-search",exchange -> {
      assertEquals("GET",exchange.getRequestMethod());
      assertEquals("test-key",exchange.getRequestHeaders().getFirst("X-Service-Key"));
      assertEquals(0,exchange.getRequestBody().readAllBytes().length);
      var query=new HashMap<String,String>();
      for(String parameter:exchange.getRequestURI().getRawQuery().split("&")) {
        String[] pair=parameter.split("=",2);
        query.put(java.net.URLDecoder.decode(pair[0],StandardCharsets.UTF_8),
            java.net.URLDecoder.decode(pair[1],StandardCharsets.UTF_8));
      }
      observed.set(query);
      byte[] body="{\"success\":true,\"data\":[]}".getBytes(StandardCharsets.UTF_8);
      exchange.sendResponseHeaders(200,body.length);exchange.getResponseBody().write(body);exchange.close();
    });
    server.start();
    try {
      var client=new AgentClient("http://127.0.0.1:"+server.getAddress().getPort(),"test-key",new JsonMapper());
      assertTrue(client.get("/capabilities/poi-search",Map.of("keywords","故宫 & 天坛","city","北京","citylimit",false)).path("success").asBoolean());
      assertEquals(Map.of("keywords","故宫 & 天坛","city","北京","citylimit","false"),observed.get());
    } finally {server.stop(0);}
  }
  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.CsvSource({
      "409,CAMPAIGN_WORKFLOW_EXHAUSTED,AGENT_UNAVAILABLE", "409,VERSION_CONFLICT,AGENT_UNAVAILABLE",
      "409,malformed,AGENT_UNAVAILABLE", "429,CAMPAIGN_SAMPLE_NOT_REGISTERED,AGENT_BUSY"})
  void unrecognizedRejectionsKeepUpstreamMapping(int status, String code, String expected) throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    server.createContext("/internal/v1/capabilities/poi-search", exchange -> {
      byte[] body = ("malformed".equals(code) ? code : new JsonMapper().writeValueAsString(Map.of("code", code)))
          .getBytes(StandardCharsets.UTF_8);
      exchange.sendResponseHeaders(status, body.length);
      exchange.getResponseBody().write(body);
      exchange.close();
    });
    server.start();
    try {
      var client = new AgentClient("http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      var error = assertThrows(ApiException.class, () -> client.get("/capabilities/poi-search", Map.of()));
      assertEquals(503, error.status);
      assertEquals(expected, error.code);
    } finally {
      server.stop(0);
    }
  }

  @Test
  void agentCapacityRejectionDoesNotOpenTheDependencyCircuit() throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    var calls = new AtomicInteger();
    server.createContext(
        "/internal/v1/capabilities/research",
        exchange -> {
          int call = calls.incrementAndGet();
          byte[] body = (call <= 6 ? "{\"code\":\"AGENT_CAPACITY_REJECTED\"}" : "{}")
              .getBytes(StandardCharsets.UTF_8);
          exchange.sendResponseHeaders(call <= 6 ? 429 : 200, body.length);
          exchange.getResponseBody().write(body);
          exchange.close();
        });
    server.start();
    try {
      var client =
          new AgentClient(
              "http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      for (int i = 0; i < 6; i++) {
        var error = assertThrows(ApiException.class, () -> client.post("/capabilities/research", Map.of()));
        assertEquals("AGENT_BUSY", error.code);
      }
      assertNotNull(client.post("/capabilities/research", Map.of()));
      assertEquals(7, calls.get());
    } finally {
      server.stop(0);
    }
  }

  @Test
  void preservesStreamEventsWithoutHttp2UpgradeOrAutomaticRetry() throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    var calls = new AtomicInteger();
    server.createContext(
        "/internal/v1/executions",
        exchange -> {
          calls.incrementAndGet();
          assertNull(exchange.getRequestHeaders().getFirst("Upgrade"));
          assertEquals("test-key", exchange.getRequestHeaders().getFirst("X-Service-Key"));
          assertEquals("trace-test", exchange.getRequestHeaders().getFirst("X-Request-ID"));
          byte[] body =
              ": heartbeat\n\nevent: progress\ndata: {\"percent\":10}\n\nevent: result\ndata: {\"execution_id\":\"test\"}\n\n"
                  .getBytes(StandardCharsets.UTF_8);
          exchange.getResponseHeaders().add("Content-Type", "text/event-stream");
          exchange.sendResponseHeaders(200, body.length);
          exchange.getResponseBody().write(body);
          exchange.close();
        });
    server.start();
    try {
      var client =
          new AgentClient(
              "http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      var events = new ArrayList<String>();
      client.generate(
          Map.of("request_id", "trace-test"),
          Duration.ofSeconds(3),
          (event, data) -> events.add(event));
      assertEquals(List.of("progress", "result"), events);
      assertEquals(1, calls.get());
    } finally {
      server.stop(0);
    }
  }

  @Test
  void disconnectedStreamFailsWithoutRegenerating() throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    var calls = new AtomicInteger();
    server.createContext(
        "/internal/v1/executions",
        exchange -> {
          calls.incrementAndGet();
          byte[] body = "event: progress\ndata: {}\n\n".getBytes(StandardCharsets.UTF_8);
          exchange.sendResponseHeaders(200, body.length);
          exchange.getResponseBody().write(body);
          exchange.close();
        });
    server.start();
    try {
      var client =
          new AgentClient(
              "http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      assertThrows(
          java.io.EOFException.class,
          () -> client.generate(Map.of(), Duration.ofSeconds(3), (event, data) -> {}));
      assertEquals(1, calls.get());
    } finally {
      server.stop(0);
    }
  }

  @Test
  void genericCapabilityStreamForwardsTokenAndTerminalResult() throws Exception {
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    server.createContext(
        "/internal/v1/capabilities/research/stream",
        exchange -> {
          byte[] body = ("event: token\ndata: {\"delta\":\"预约\"}\n\n"
              + "event: result\ndata: {\"answer\":\"预约\"}\n\n")
              .getBytes(StandardCharsets.UTF_8);
          exchange.getResponseHeaders().add("Content-Type", "text/event-stream");
          exchange.sendResponseHeaders(200, body.length);
          exchange.getResponseBody().write(body);
          exchange.close();
        });
    server.start();
    try {
      var client = new AgentClient(
          "http://127.0.0.1:" + server.getAddress().getPort(), "test-key", new JsonMapper());
      var events = new ArrayList<String>();
      client.stream("/capabilities/research/stream", Map.of(), Duration.ofSeconds(3),
          (event, data) -> events.add(event + ":" + data.path("answer").asText(data.path("delta").asText(""))));
      assertEquals(List.of("token:预约", "result:预约"), events);
    } finally {
      server.stop(0);
    }
  }
}
