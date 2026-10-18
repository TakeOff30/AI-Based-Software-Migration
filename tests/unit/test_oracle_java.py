"""Oracle preservation for JUnit test files: harness edits pass, oracle edits are rejected."""

from __future__ import annotations

import pytest

from graph.oracle import checker_for

BEFORE = """
import javax.persistence.EntityManager;
import javax.persistence.EntityNotFoundException;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ItemRepositoryTest {
    @Test
    void findsItem() {
        EntityManager em = javax.persistence.Persistence.createEntityManagerFactory("pu").createEntityManager();
        Item item = new ItemRepository(em).find(1L);
        assertEquals("pen", item.getName());
        assertTrue(item.getPrice() > 2);
    }

    @Test
    void missingItemThrows() {
        assertThrows(EntityNotFoundException.class, () -> repo(1L).find(99L));
    }
}
"""


def _reasons(
    before: str, after: str, prefixes: tuple[str, ...] = ("javax.persistence",),
    replacements: tuple[str, ...] = ("jakarta.persistence",),
) -> list[str]:
    checker = checker_for("maven", library_prefixes=prefixes, replacement_prefixes=replacements)
    return [v.reason for v in checker.compare(before, after)]


def test_accepts_javax_to_jakarta_harness_migration():
    after = BEFORE.replace("javax.persistence", "jakarta.persistence").replace(
        "item.getName()", "item.name()"
    )
    assert _reasons(BEFORE, after) == []


def test_rejects_library_exception_swapped_for_a_type_outside_the_replacements():
    after = BEFORE.replace("javax.persistence.EntityNotFoundException", "com.acme.testing.FakeNotFound").replace(
        "assertThrows(EntityNotFoundException.class", "assertThrows(FakeNotFound.class"
    )
    assert _reasons(BEFORE, after) == ["assert_changed"]


def test_accepts_added_assert():
    after = BEFORE.replace(
        '        assertTrue(item.getPrice() > 2);\n',
        '        assertTrue(item.getPrice() > 2);\n        assertNotNull(item);\n',
    )
    assert _reasons(BEFORE, after) == []


def test_rejects_changed_expected_literal():
    assert _reasons(BEFORE, BEFORE.replace('"pen"', '"pencil"')) == ["assert_changed"]


def test_rejects_changed_literal_reached_through_local_variable():
    before = """
    class T {
        @Test void total() {
            int expected = 3;
            assertEquals(expected, compute());
        }
    }
    """
    assert _reasons(before, before.replace("int expected = 3;", "int expected = 4;")) == ["assert_changed"]


def test_rejects_changed_operator():
    assert _reasons(BEFORE, BEFORE.replace("getPrice() > 2", "getPrice() >= 2")) == ["assert_changed"]


def test_rejects_actual_side_replaced_by_literal():
    after = BEFORE.replace('assertEquals("pen", item.getName());', 'assertEquals("pen", "pen");')
    assert _reasons(BEFORE, after) == ["assert_changed"]


def test_rejects_removed_assert():
    after = BEFORE.replace("        assertTrue(item.getPrice() > 2);\n", "")
    assert _reasons(BEFORE, after) == ["assert_removed"]


def test_rejects_assert_swallowed_by_try_catch():
    after = BEFORE.replace(
        "        assertTrue(item.getPrice() > 2);\n",
        "        try { assertTrue(item.getPrice() > 2); } catch (AssertionError e) { }\n",
    )
    assert _reasons(BEFORE, after) == ["assert_changed"]


def test_rejects_changed_assertj_chain_value():
    before = """
    class T {
        @Test void body() {
            assertThat(client.get("/a").body()).isEqualTo("ok").hasSize(2);
        }
    }
    """
    assert _reasons(before, before.replace("hasSize(2)", "hasSize(3)")) == ["assert_changed"]


def test_rejects_changed_hamcrest_matcher():
    before = """
    class T {
        @Test void body() {
            assertThat(response.status(), equalTo(200));
        }
    }
    """
    assert _reasons(before, before.replace("equalTo(200)", "greaterThan(200)")) == ["assert_changed"]


def test_rejects_removed_test():
    after = BEFORE.replace(
        "    @Test\n    void missingItemThrows() {\n"
        "        assertThrows(EntityNotFoundException.class, () -> repo(1L).find(99L));\n    }\n",
        "",
    )
    assert _reasons(BEFORE, after) == ["test_removed"]


def test_rejects_renamed_test():
    assert _reasons(BEFORE, BEFORE.replace("void findsItem()", "void findsItemV2()")) == ["test_removed"]


def test_counts_junit3_methods_as_tests():
    before = """
    public class LegacyTest extends junit.framework.TestCase {
        public void testAdd() { assertEquals(2, 1 + 1); }
    }
    """
    assert _reasons(before, before.replace("testAdd", "checkAdd")) == ["test_removed"]


def test_rejects_fewer_csv_cases():
    before = """
    class T {
        @ParameterizedTest
        @CsvSource({"1,1", "2,4", "3,9"})
        void square(int n, int sq) { assertEquals(sq, square(n)); }
    }
    """
    after = before.replace(', "3,9"', "")
    assert _reasons(before, after) == ["test_data_changed", "node_ids_missing"]


def test_rejects_changed_value_source():
    before = """
    class T {
        @ParameterizedTest
        @ValueSource(ints = {1, 2})
        void positive(int n) { assertTrue(n > 0); }
    }
    """
    assert _reasons(before, before.replace("{1, 2}", "{1, 5}")) == ["test_data_changed"]


@pytest.mark.parametrize(
    "edit",
    [
        ("    @Test\n    void findsItem()", '    @Test\n    @Disabled("later")\n    void findsItem()'),
        ("    @Test\n    void findsItem()", "    @Test\n    @Ignore\n    void findsItem()"),
        ("    @Test\n    void findsItem()", '    @Test\n    @DisabledOnOs(OS.LINUX)\n    void findsItem()'),
        ("        Item item =", "        Assumptions.assumeTrue(false);\n        Item item ="),
        ("class ItemRepositoryTest {", "@Disabled\nclass ItemRepositoryTest {"),
    ],
)
def test_rejects_added_skip(edit):
    old, new = edit
    assert _reasons(BEFORE, BEFORE.replace(old, new)) == ["skip_added"]


def test_rejects_outgoing_library_exception_widened_to_java_lang():
    after = BEFORE.replace("assertThrows(EntityNotFoundException.class", "assertThrows(RuntimeException.class")
    assert _reasons(BEFORE, after) == ["assert_changed"]


def test_rejects_changed_java_lang_exception():
    before = """
    class T {
        @Test void parse() { assertThrows(IllegalArgumentException.class, () -> parse("x")); }
    }
    """
    after = before.replace("IllegalArgumentException", "RuntimeException")
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_changed_junit4_expected_exception():
    before = """
    import org.junit.Test;
    public class T {
        @Test(expected = IllegalStateException.class)
        public void fails() { service.run(); }
    }
    """
    after = before.replace("IllegalStateException", "Exception")
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_file_that_does_not_parse():
    assert _reasons(BEFORE, BEFORE.replace("void findsItem() {", "void findsItem( {")) == ["parse_error"]


def test_accepts_library_constant_rewritten_as_an_expression():
    before = """
    class T {
        @Test void bound() { assertEquals(Limits.MIN, lower()); }
    }
    """
    assert _reasons(before, before.replace("Limits.MIN", "-Limits.MAX")) == []


def test_rejects_sign_change_of_a_literal_and_a_changed_comparison():
    before = """
    class T {
        @Test void offset() { assertEquals(5, offset()); assertTrue(size() > 0); }
    }
    """
    assert _reasons(before, before.replace("assertEquals(5,", "assertEquals(-5,")) == ["assert_changed"]
    assert _reasons(before, before.replace("size() > 0", "size() >= 0")) == ["assert_changed"]


def test_accepts_assert_moved_into_try_finally_or_try_with_resources():
    after = BEFORE.replace(
        "        assertTrue(item.getPrice() > 2);\n",
        "        try { assertTrue(item.getPrice() > 2); } finally { em.close(); }\n",
    )
    assert _reasons(BEFORE, after) == []
    after = BEFORE.replace(
        "        assertTrue(item.getPrice() > 2);\n",
        "        try (var c = open()) { assertTrue(item.getPrice() > 2); }\n",
    )
    assert _reasons(BEFORE, after) == []


SWAP_BEFORE = """
class DependentParamTest {
    @Test void addsSpecialParam() {
        String full = "{\\"type\\":\\"DEPENDENT\\",\\"dependence\\":{}}";
        JSONObject taskNode = JSONUtils.parseObject(full);
        if (taskNode.getString("type") != null) {
            JSONObject dependent = factory.get(taskNode.getString("type")).addImportSpecialParam(taskNode);
            JSONAssert.assertEquals(taskNode.toString(), dependent.toString(), false);
        }
        String empty = "{\\"type\\":\\"DEPENDENT\\"}";
        JSONObject taskNodeEmpty = JSONUtils.parseObject(empty);
        if (taskNodeEmpty.getString("type") != null) {
            JSONObject dependent = factory.get(taskNodeEmpty.getString("type")).addImportSpecialParam(taskNode);
            JSONAssert.assertEquals(taskNodeEmpty.toString(), dependent.toString(), false);
        }
    }
}
"""


def test_rejects_changed_argument_of_a_call_that_feeds_the_actual_side():
    after = SWAP_BEFORE.replace(
        "addImportSpecialParam(taskNode);\n            JSONAssert.assertEquals(taskNodeEmpty",
        "addImportSpecialParam(taskNodeEmpty);\n            JSONAssert.assertEquals(taskNodeEmpty",
    )
    assert _reasons(SWAP_BEFORE, after, ("com.alibaba.fastjson",)) == ["assert_input_changed"]


def test_accepts_api_substitution_in_the_calls_that_feed_the_actual_side():
    after = (
        SWAP_BEFORE.replace("JSONObject ", "JsonObject ")
        .replace("JSONUtils.parseObject(full)", "JsonParser.parseString(full).getAsJsonObject()")
        .replace("JSONUtils.parseObject(empty)", "JsonParser.parseString(empty).getAsJsonObject()")
        .replace('.getString("type")', '.get("type").getAsString()')
    )
    assert _reasons(SWAP_BEFORE, after, ("com.alibaba.fastjson",), ("com.google.gson",)) == []


def test_accepts_inlined_local_and_added_target_object():
    before = """
    class T {
        @Test void parses() {
            String json = "{\\"a\\":1}";
            JSONObject parsed = JSON.parseObject(json);
            Item item = parsed.toJavaObject(Item.class);
            assertEquals(1, item.getA());
        }
    }
    """
    after = before.replace(
        "            JSONObject parsed = JSON.parseObject(json);\n            Item item = parsed.toJavaObject(Item.class);",
        '            Gson gson = new GsonBuilder().setDateFormat("yyyy-MM-dd").create();\n'
        "            Item item = gson.fromJson(json, Item.class);",
    )
    assert _reasons(before, after, ("com.alibaba.fastjson",), ("com.google.gson",)) == []


def test_rejects_swapped_field_passed_to_a_call_that_feeds_the_actual_side():
    before = """
    class T {
        @Test void serializes() {
            String out = JSON.toJSONString(fullUser);
            assertEquals(expectedJson, out);
        }
    }
    """
    after = before.replace("JSON.toJSONString(fullUser)", "gson.toJson(emptyUser)")
    assert _reasons(before, after, ("com.alibaba.fastjson",), ("com.google.gson",)) == ["assert_input_changed"]
