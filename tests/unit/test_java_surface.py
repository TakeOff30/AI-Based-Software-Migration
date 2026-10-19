"""A Java target library's public surface, read from `javap -public` output of its jar."""

from tools.java_surface import surface_from_javap

JAVAP = """Compiled from "JsonMappingException.java"
public class com.fasterxml.jackson.databind.JsonMappingException extends com.fasterxml.jackson.core.JsonProcessingException {
  public com.fasterxml.jackson.databind.JsonMappingException(java.lang.String);
  public static com.fasterxml.jackson.databind.JsonMappingException from(com.fasterxml.jackson.core.JsonParser, java.lang.String);
  public java.lang.String getMessage();
}
Compiled from "ObjectMapper.java"
public class com.fasterxml.jackson.databind.ObjectMapper extends com.fasterxml.jackson.core.ObjectCodec implements java.io.Serializable {
  protected final com.fasterxml.jackson.databind.cfg.BaseSettings _base;
  public com.fasterxml.jackson.databind.ObjectMapper();
  public <T> T readValue(java.lang.String, java.lang.Class<T>) throws java.io.IOException, com.fasterxml.jackson.core.JsonParseException;
  public <T> T readValue(java.lang.String, com.fasterxml.jackson.core.type.TypeReference) throws java.io.IOException;
  public com.fasterxml.jackson.databind.node.ObjectNode createObjectNode();
}
Compiled from "ArrayNode.java"
public class com.fasterxml.jackson.databind.node.ArrayNode extends com.fasterxml.jackson.databind.node.ContainerNode<com.fasterxml.jackson.databind.node.ArrayNode> {
  public com.fasterxml.jackson.databind.node.ArrayNode add(com.fasterxml.jackson.databind.JsonNode);
  public static final int MAX = 10;
}
Compiled from "SerializationFeature.java"
public final class com.fasterxml.jackson.databind.SerializationFeature extends java.lang.Enum<com.fasterxml.jackson.databind.SerializationFeature> implements com.fasterxml.jackson.databind.cfg.ConfigFeature {
  public static final com.fasterxml.jackson.databind.SerializationFeature INDENT_OUTPUT;
}
"""


def test_classes_methods_fields_and_exceptions_get_their_kinds_and_short_signatures():
    surface = surface_from_javap("com.fasterxml.jackson.core:jackson-databind", "2.9.8", JAVAP)

    kinds = surface.kinds
    assert surface.import_roots == ["com.fasterxml.jackson.databind"]
    assert kinds["com.fasterxml.jackson.databind"] == "module" and kinds["com.fasterxml.jackson.databind.node"] == "module"
    assert kinds["com.fasterxml.jackson.databind.JsonMappingException"] == "exception"
    assert kinds["com.fasterxml.jackson.databind.ObjectMapper"] == "class"
    assert kinds["com.fasterxml.jackson.databind.ObjectMapper.readValue"] == "function"
    assert kinds["com.fasterxml.jackson.databind.SerializationFeature.INDENT_OUTPUT"] == "attribute"
    assert "com.fasterxml.jackson.databind.ObjectMapper._base" not in kinds
    assert surface.signatures["com.fasterxml.jackson.databind.ObjectMapper"] == "()"
    assert surface.signatures["com.fasterxml.jackson.databind.ObjectMapper.readValue"] == (
        "(String, Class<T>) -> T | (String, com.fasterxml.jackson.core.type.TypeReference) -> T")
    assert surface.signatures["com.fasterxml.jackson.databind.JsonMappingException.from"] == (
        "(com.fasterxml.jackson.core.JsonParser, String) -> JsonMappingException  [static]")
