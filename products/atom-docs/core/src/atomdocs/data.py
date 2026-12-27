"""Data-layer contracts derived from Ingestion Records and Pydantic classes."""

from __future__ import annotations

from atomdocs.data_derivations import project_property_derivations
from atomdocs.data_materialization import (
    materialize_object,
    materialize_record,
    project_object_graph,
)
from atomdocs.data_models import (
    Class,
    DataDiagnostic,
    DerivationDefinition,
    DerivationOperand,
    DerivationOperandDefinition,
    DerivationOperandKind,
    DerivationOperator,
    Field,
    FieldKind,
    Object,
    ObjectGraph,
    ObjectRelation,
    Property,
    PropertyDerivation,
    RelationKind,
)
from atomdocs.data_schema import describe_class


# Compatibility aliases. Canonical public code should use Class/Object/Property.
Model = Class
Instance = Object
InstanceRelation = ObjectRelation
InstanceGraph = ObjectGraph
describe_model = describe_class
instantiate = materialize_object
instantiate_record = materialize_record
project_instance_graph = project_object_graph
