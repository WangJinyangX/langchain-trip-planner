package com.tripplanner.api;

public class ApiException extends RuntimeException {
  public final int status;
  public final String code;

  public static boolean isOutboundQuota(String code) {
    return "USER_OUTBOUND_QUOTA".equals(code) || "OUTBOUND_BUDGET_EXHAUSTED".equals(code)
        || "CAMPAIGN_BUDGET_EXHAUSTED".equals(code);
  }

  public static ApiException planningFailure(String code) {
    return isOutboundQuota(code) ? new ApiException(429, "外部调用额度已用完", code)
        : new ApiException(503, "规划未完成", code);
  }

  public ApiException(int status, String message) {
    this(status, message, "");
  }

  public ApiException(int status, String message, String code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}
