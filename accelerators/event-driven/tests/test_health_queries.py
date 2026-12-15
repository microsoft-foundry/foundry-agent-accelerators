import unittest

import health_queries


class HealthQueryTests(unittest.TestCase):
    def test_role_can_differ_from_agent_span_name(self):
        query = health_queries.per_record(agent_role="myenv-triage")
        self.assertIn(f'cloud_RoleName == "myenv-triage" and name == "invoke_agent {health_queries.AGENT}"', query)
        self.assertIn('cloud_RoleName == "myenv-triage" and name startswith \'execute_tool\'', query)
        self.assertIn("customDimensions['triage.route']", query)
        self.assertNotIn("gen_ai.output.messages", query)
        self.assertIn('"myenv-triage"', health_queries.exceptions(agent_role="myenv-triage"))
        failed = health_queries.failed_tools(agent_role="myenv-triage")
        self.assertIn('cloud_RoleName == "myenv-triage"', failed)
        self.assertIn("tostring(success) == 'False'", failed)
        self.assertIn("gen_ai.tool.name", failed)

    def test_exceptions_omit_uncorrelated_exporter_errors(self):
        query = health_queries.exceptions()
        self.assertIn("operation_Id != '00000000000000000000000000000000'", query)

    def test_retry_query_excludes_unmeasured_calls_from_the_denominator(self):
        query = health_queries.tool_retries(agent_role="myenv-triage")
        self.assertIn('cloud_RoleName == "myenv-triage"', query)
        self.assertIn("tostring(customDimensions['gen_ai.operation.name']) == 'execute_tool'", query)
        self.assertIn("| where isnotnull(retries)\n| summarize calls = count()", query)
        self.assertIn("retried_calls = countif(retries > 0)", query)

    def test_role_is_escaped_in_kql(self):
        query = health_queries.per_record(agent_role='role"name')
        self.assertIn('cloud_RoleName == "role\\"name"', query)

    def test_half_hour_window_is_supported(self):
        self.assertIn("let window = 0.5h;", health_queries.per_record(0.5))
        self.assertIn("ago(0.5h)", health_queries.front_door(0.5))

    def test_all_retained_telemetry_omits_time_predicates(self):
        for make_query in (health_queries.per_record, health_queries.front_door, health_queries.exceptions,
                           health_queries.failed_tools, health_queries.tool_retries):
            with self.subTest(query=make_query.__name__):
                self.assertNotIn("ago(", make_query(None))
                self.assertIn("168h", make_query(168))


if __name__ == "__main__":
    unittest.main()
