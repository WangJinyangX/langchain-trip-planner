package com.tripplanner.api;

public class ApiException extends RuntimeException {
  public final int status;
  public final String code;

  public static boolean isOutboundQuota(String code) {
    return "USER_OUTBOUND_QUOTA".equals(code) || "OUTBOUND_BUDGET_EXHAUSTED".equals(code)
        || "CAMPAIGN_BUDGET_EXHAUSTED".equals(code) || "CAMPAIGN_WORKFLOW_EXHAUSTED".equals(code);
  }

  public static boolean isOutboundRejection(int status, String code) {
    return (status == 429 && isOutboundQuota(code)) || (status == 409 && isCampaignConflict(code));
  }

  private static boolean isCampaignConflict(String code) {
    return switch (code) {
      case "CAMPAIGN_SAMPLE_NOT_REGISTERED", "CAMPAIGN_PHASE_MISMATCH", "CAMPAIGN_SAMPLE_MISMATCH",
          "CAMPAIGN_SAMPLE_REUSED", "CAMPAIGN_ID_MISMATCH", "CAMPAIGN_SAMPLE_REGISTRY_CHANGED",
          "CAMPAIGN_SAMPLE_REGISTRY_EXHAUSTED", "CAMPAIGN_REST_REQUIRED" -> true;
      default -> false;
    };
  }

  private static boolean isMealConflict(String code) {
    return "MEAL_UNAVAILABLE".equals(code) || "MEAL_CONSTRAINT_UNMET".equals(code);
  }

  public static String taskFailureMessage(String code) {
    return isMealConflict(code)
        ? "无法保留指定餐次，请调整要求后再预览" : "规划未完成，请查看任务状态后重试";
  }

  public static ApiException planningFailure(String code) {
    if (isMealConflict(code)) return new ApiException(409, taskFailureMessage(code), code);
    if (isCampaignConflict(code)) return new ApiException(409, "验收批次拒绝本次调用", code);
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
